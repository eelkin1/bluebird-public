"""`bb lint`: the number check (level 3.2; Product Document section 10, desk standards 3).

A parser, not a reviewer. On the draft (placeholders not yet filled):
- every bare digit outside a placeholder must match an allowlisted pattern (times, dates,
  highways, run cycles, names with digits; `config/lint.yaml`), else it is an untraced number;
  so is any non-ASCII digit or fraction (½, ２８) and a number in words ("three inches", "fifty",
  "percent"; `number_words` in the config);
- every placeholder must be well formed, resolve (bb.refs) and use a known format; probability
  formats need a value in [0, 1];
- a `judgment` ref only on a line that is a dissent, bust story or S-other line;
- a diagnostic word (CAPE, shear, frontogenesis ...) must share its sentence with a placeholder.

`bb lint --quick` is for the quick take: the same checks, plus only baseline, NBM and official
refs may appear; it never blocks: each sentence holding an untraced number or a disallowed or
broken ref is removed, and the cleaned text is returned with the list of what was removed.

    bb lint --case <id> --run RUN [--quick]

reads the run's `draft.md` (with --quick, `quick_draft.md`, and writes the cleaned `quick.md`);
no command takes a path (bb.output). Prints {"ok": ..., "errors": [...]} and appends one line to
the run's `lint.jsonl` (for "lint passes first try"); exit 0 clean, 1 errors. --quick always
exits 0 with "removed".
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

from bb import config, refs, render

SENTENCE = re.compile(r"[^.!?\n]+(?:[.!?]+|$)", re.M)


def _cfg() -> dict:
    return config.load("lint")


def _allow(cfg) -> list[re.Pattern]:
    return [re.compile(p, re.I | re.M) for p in cfg["allow"]]


def _plain_res(cfg) -> list[tuple[re.Pattern, str]]:
    """"""
    return [(re.compile(r["pattern"], re.I if r.get("ignore_case", True) else 0), r["why"])
            for r in cfg.get("plain_words") or []]


def bare_digits(text: str, cfg: dict | None = None) -> list[tuple[int, str]]:
    """(offset, token) for each number typed outside a placeholder (bb/numcheck.py)."""
    from bb import numcheck
    return numcheck.bare_digits(text, cfg or _cfg())


def sentences(text: str) -> list[tuple[int, int]]:
    """Sentence spans, with placeholders masked so the dots in ref paths don't split them."""
    masked = refs.PLACEHOLDER.sub(lambda m: "x" * len(m.group(0)), text)
    return [(m.start(), m.end()) for m in SENTENCE.finditer(masked) if m.group(0).strip()]


def _line(text: str, pos: int) -> str:
    a = text.rfind("\n", 0, pos) + 1
    b = text.find("\n", pos)
    return text[a: b if b != -1 else len(text)]


def check(text: str, case_id: str, run_id: str | None, root: Path | None = None,
          quick: bool = False, cfg: dict | None = None) -> list[dict]:
    """One error dict per problem: {kind, at, text, why}."""
    cfg = cfg or _cfg()
    errs = []
    for pos, tok in bare_digits(text, cfg):
        errs.append({"kind": "untraced", "at": pos, "text": tok,
                     "why": f"bare number {tok!r} with no {{{{ref:...}}}} behind it"})
    for m in re.finditer(r"<<WRITE:[^>]*>>|<<|>>", text):     # skeleton slots (desk reliability seg 10)
        errs.append({"kind": "slot", "at": m.start(), "text": m.group(0)[:80],
                     "why": "a <<WRITE: ...>> slot is still in the draft: replace it with your prose"})
    stripped = refs.PLACEHOLDER.sub("", text)
    for m in re.finditer(r"\{\{|\}\}", stripped):
        errs.append({"kind": "malformed", "at": m.start(), "text": m.group(0),
                     "why": "malformed placeholder (use {{ref:<id>|<format>}})"})
        break
    ctx = [w.lower() for w in cfg["judgment_context"]]
    for m in refs.PLACEHOLDER.finditer(text):
        ref, f = m["ref"], m["fmt"]
        if f not in render.FORMATS:
            errs.append({"kind": "format", "at": m.start(), "text": m.group(0), "why": f"unknown format {f!r}"})
            continue
        try:
            val, kind, cmd = refs.resolve(ref, case_id, run_id, root)
            render.fmt(val, f, kind)
        except (refs.RefError, ValueError) as e:
            errs.append({"kind": "unresolved", "at": m.start(), "text": m.group(0), "why": str(e)})
            continue
        if kind == "judgment" and not any(w in _line(text, m.start()).lower() for w in ctx):
            errs.append({"kind": "judgment", "at": m.start(), "text": m.group(0),
                         "why": "judgment numbers only in dissent, bust-story or S-other lines"})
        if quick and kind != "event" and (kind != "computed" or cmd not in cfg["quick_commands"]):
            errs.append({"kind": "quick_ref", "at": m.start(), "text": m.group(0),
                         "why": f"the quick take cites only baseline, NBM and official refs ({cmd or kind})"})
    if not quick:
        blanked = refs.PLACEHOLDER.sub(lambda x: " " * len(x.group(0)), text)
        for pat, why in _plain_res(cfg):
            for m in pat.finditer(blanked):
                errs.append({"kind": "jargon", "at": m.start(), "text": m.group(0),
                             "why": f"{why} (write it for Owner in plain words)"})
    blank = refs.PLACEHOLDER.sub(lambda x: " " * len(x.group(0)), text)
    for m in re.finditer(cfg.get("probability_words", r"(?!x)x"), blank, re.I):
        errs.append({"kind": "prob_word", "at": m.start(), "text": m.group(0),
                     "why": f"probability word {m.group(0)!r} typed by hand: a word never appears "
                            "without its number, so use a pctword or word ref (section 17)"})
    for a, b in sentences(text):
        sent = text[a:b]
        for wd in cfg["diagnostic_words"]:
            if re.search(rf"\b{re.escape(wd)}\b", sent, 0 if wd.isupper() else re.I) and not refs.PLACEHOLDER.search(sent):
                errs.append({"kind": "diagnostic", "at": a, "text": wd,
                             "why": f"diagnostic {wd!r} with no bb number in the sentence"})
    return sorted(errs, key=lambda e: e["at"])


def check_draft(text: str, case_id: str, run_id: str, root: Path | None = None) -> list[dict]:
    """The whole-draft gate"""
    errs = check(text, case_id, run_id, root)
    errs += code_line_errors(text, case_id, run_id, root)
    errs += headline_errors(text, case_id, run_id, root)
    errs += label_errors(text, case_id, run_id, root)
    return sorted(errs, key=lambda e: e["at"])


def code_line_errors(text: str, case_id: str, run_id: str, root: Path | None = None) -> list[dict]:
    """Lines code wrote into the run's skeleton must survive exactly (desk reliability seg 11)."""
    from bb import case as bbcase
    try:
        sk = bbcase.run_dir(case_id, run_id, root) / "skeleton.md"
    except bbcase.CaseError:
        return []
    if not sk.is_file():
        return []
    from bb import skeleton
    return [{"kind": "code_line", "at": 0, "text": frag[:120],
             "why": "code wrote this and it must stay exactly as written; put it back: " + frag[:300]}
            for frag in skeleton.missing_code(text, sk.read_text())]


def quick(text: str, case_id: str, run_id: str | None, root: Path | None = None,
          cfg: dict | None = None) -> tuple[str, list[str]]:
    """Remove every sentence that holds an error; return (clean text, removed sentences)."""
    errs = check(text, case_id, run_id, root, quick=True, cfg=cfg)
    bad = {e["at"] for e in errs}
    out, removed, last = [], [], 0
    for a, b in sentences(text):
        if any(a <= x < b for x in bad):
            out.append(text[last:a])
            removed.append(text[a:b].strip())
            last = b
    out.append(text[last:])
    clean = re.sub(r"[ \t]{2,}", " ", "".join(out)).strip()
    return clean, removed


def quick_lead(text: str, case_id: str) -> tuple[str, str | None]:
    """The quick take leads with code's number (level BQ segment 6, fix B5; Q2's quick take said
    "unlikely" with no number, Q1's "probably yes" with none). If code has a number for E1 and the
    text cites none of the quick record's event numbers, code puts one sentence first. Returns
    (text, the sentence added or None)."""
    from bb import skeleton
    from bb import case as bbcase
    try:
        qr = skeleton.quick_record(case_id)
        q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    except (bbcase.CaseError, OSError, ValueError):
        return text, None
    if not qr or not q.get("events"):
        return text, None
    n = skeleton.quick_number(case_id, q["events"][0]["id"])
    if n is None or re.search(r"\{\{ref:" + re.escape(qr[0]) + r"\.events\.\d+\.p\|", text):
        return text, None
    lead = f"{{{{ref:q-{q['events'][0]['id']}.line|line}}}}: {{{{ref:{n[0]}|pctword}}}}."
    return f"{lead} {text}".strip(), lead


WARN_KINDS = {"jargon"}


def headline_errors(text: str, case_id: str, run_id: str, root: Path | None = None) -> list[dict]:
    """The team's number for the first numbered event must be the headline: above the fold, and
    before any model-baseline number there (JC-114 page line 2; Q1's disowned headline)."""
    from bb import case as bbcase
    from bb.skeleton import FOLD
    try:
        asm = json.loads((bbcase.run_dir(case_id, run_id, root) / "assembled.json").read_text())
    except (OSError, ValueError, bbcase.CaseError):
        return []
    head = next((e["event"] for e in asm.get("events", []) if e.get("p_team") is not None), None)
    if head is None:
        return []
    top = text.split(FOLD)[0]
    team = re.search(r"\{\{ref:asm-" + re.escape(head) + r"\.p_team\|", top)
    if not team:
        return [{"kind": "headline", "at": 0, "text": f"asm-{head}.p_team",
                 "why": f"the team's number for {head} must appear above the fold as the headline: "
                        f"{{{{ref:asm-{head}.p_team|pctword}}}}"}]
    base = re.search(r"\{\{ref:base-" + re.escape(head) + r"\.p_base\|", top)
    if base and base.start() < team.start():
        return [{"kind": "headline", "at": base.start(), "text": f"base-{head}.p_base",
                 "why": "the model baseline comes before the team's number: lead with the team's number; the "
                        "baseline is a reference"}]
    return []


def label_errors(text: str, case_id: str, run_id: str, root: Path | None = None) -> list[dict]:
    """"""
    from bb import case as bbcase
    from bb.skeleton import FOLD
    try:
        q = json.loads((bbcase.case_path(case_id, root) / "question.json").read_text())
        asm = json.loads((bbcase.run_dir(case_id, run_id, root) / "assembled.json").read_text())
    except (OSError, ValueError, bbcase.CaseError):
        return []
    if q.get("night_desk"):
        return []
    out, top = [], text.split(FOLD)[0]
    for e in (x["event"] for x in asm.get("events", []) if x.get("p_team") is not None):
        m = re.search(r"\{\{ref:asm-" + re.escape(e) + r"\.p_team\|", top)
        if not m:
            if any(x.get("id") == e and x.get("asked") for x in q.get("events") or []):
                out.append({"kind": "asked", "at": 0, "text": f"asm-{e}.p_team",
                            "why": f"he asked for this himself, so its number goes above the fold: {{{{ref:q-{e}.line|line}}}}, "
                                   f"{{{{ref:asm-{e}.p_team|pctword}}}}"})
            continue
        a, b = top.rfind("\n\n", 0, m.start()), top.find("\n\n", m.end())
        if f"{{{{ref:q-{e}.line|line}}}}" not in top[max(a, 0): b if b != -1 else len(top)]:
            out.append({"kind": "unlabelled", "at": m.start(), "text": m.group(0),
                        "why": f"say what this is the chance of, amount included, in the same paragraph: {{{{ref:q-{e}.line|line}}}}"})
    return out


def _near(text: str, e: dict, width: int = 50) -> str:
    """The words around an error, so the cause of a failed try is visible from the record (4.2)."""
    at = e.get("at")
    if not isinstance(at, int) or e.get("kind") == "code_line" or not text:
        return ""
    return " ".join(text[max(0, at - width):at + width].split())


def main(argv: list[str] | None = None) -> int:
    from datetime import datetime, timezone
    from bb import case as bbcase
    from bb.output import atomic_write
    ap = argparse.ArgumentParser(prog="bb lint")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args(argv)
    try:
        rdir = bbcase.run_dir(a.case, a.run)
        text = (rdir / ("quick_draft.md" if a.quick else "draft.md")).read_text()
    except (bbcase.CaseError, OSError) as e:
        print(json.dumps({"ok": False, "errors": [{"kind": "io", "why": str(e)}]}))
        return 1
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if a.quick:
        clean, removed = quick(text, a.case, a.run)
        clean, lead = quick_lead(clean, a.case)
        atomic_write(rdir / "quick.md", (clean + "\n").encode())
        rec = {"ok": True, "quick": True, "removed": removed} | ({"lead_added": lead} if lead else {})
    else:
        errs = check_draft(text, a.case, a.run)   # with code-written lines and the headline
        warns = [e for e in errs if e["kind"] in WARN_KINDS]       # BQ: read and fix if it reads wrong
        errs = [e for e in errs if e["kind"] not in WARN_KINDS]
        rec = {"ok": not errs, "errors": errs, "warnings": warns}
    with open(rdir / "lint.jsonl", "a") as f:
        f.write(json.dumps({"utc": stamp, "quick": a.quick, "ok": rec["ok"],
                            "n": len(rec.get("errors", rec.get("removed", []))),
                            "errors": [{"kind": e.get("kind"), "text": str(e.get("text", ""))[:120],
                                        "why": str(e.get("why", ""))[:160], "near": _near(text, e)}
                                       for e in rec.get("errors", [])][:12],
                            "warnings": [{"kind": e.get("kind"), "text": str(e.get("text", ""))[:120],
                                          "why": str(e.get("why", ""))[:160]}
                                         for e in rec.get("warnings", [])][:8]}) + "\n")
    print(json.dumps(rec))
    return 0 if rec["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
