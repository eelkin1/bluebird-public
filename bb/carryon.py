""""""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path

from bb import case as bbcase
from bb.output import atomic_write

MIN_VOICES = 2            # one forecaster's odds are an opinion; two or more make a median


def _read(p: Path) -> dict:
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(p: Path, obj: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(p, (json.dumps(obj, indent=1) + "\n").encode())


def question(case: str) -> dict:
    return _read(bbcase.case_path(case) / "question.json")


def memos(case: str, run: str) -> dict[str, dict]:
    """Each forecaster's latest readable memo (round two over round one), the Red Team and Wildcard included."""
    rdir, out = bbcase.run_dir(case, run), {}
    for sub in ("memos/r1", "challenge", "memos/r2"):
        for p in sorted((rdir / sub).glob("*.json")) if (rdir / sub).is_dir() else []:
            if not p.name.endswith(".check.json") and (d := _read(p)):
                out[p.stem] = d
    return out


def own_odds(case: str, run: str) -> dict[str, dict]:
    """{event: {p, n, seats}}: the median of the forecasters' own odds, where at least MIN_VOICES gave one."""
    from bb import skillq
    ids = {e.get("id") for e in question(case).get("events") or []}
    got: dict[str, dict[str, float]] = {}
    for seat, memo in memos(case, run).items():
        try:
            for eid, p in skillq.answers(memo).items():
                if eid in ids:
                    got.setdefault(eid, {})[seat] = p
        except (AttributeError, TypeError):
            continue
    return {e: {"p": round(statistics.median(v.values()), 4), "n": len(v), "seats": sorted(v)}
            for e, v in got.items() if len(v) >= MIN_VOICES}


def quick_odds(case: str) -> dict[str, float]:
    from bb import skeleton
    out = {}
    for e in question(case).get("events") or []:
        try:
            n = skeleton.quick_number(case, e["id"])
        except Exception:  # noqa: BLE001 - no quick take: nothing to borrow
            n = None
        if n and n[1] is not None:
            out[e["id"]] = float(n[1])
    return out


def baseline(case: str, run: str, why: str) -> None:
    """The run's baseline.json, empty but valid, when code could not make one."""
    p = bbcase.run_dir(case, run) / "baseline.json"
    if not _read(p).get("events"):
        _write(p, {"schema": "baseline.v1", "case": case, "label": "uncalibrated", "events": [
            {"event": e.get("id"), "p_base": None, "gaps": [why[:200]]} for e in question(case).get("events") or []]})
    ip = p.with_name("baseline_inputs.json")
    if not ip.is_file():
        _write(ip, {"partial": True, "partial_reasons": [why[:200]]})


def assembled(case: str, run: str, why: str) -> None:
    """assembled.json from the models' numbers alone, when the team's moves could not be combined."""
    rdir = bbcase.run_dir(case, run)
    base = _read(rdir / "baseline.json")
    if not base.get("events"):
        baseline(case, run, why)
        base = _read(rdir / "baseline.json")
    _write(rdir / "assembled.json", {"schema": "assembled.v1", "case": case, "label": base.get("label") or "uncalibrated",
                                     "carried_on": why[:200], "events": [
        {"event": e.get("event"), "p_base": e.get("p_base"), "p_team": e.get("p_base"), "moves": [],
         "label": e.get("label") or "uncalibrated"} for e in base["events"]]})


def fill(case: str, run: str) -> list[str]:
    """Give every event without a number the next best one, labelled. -> the events filled."""
    p = bbcase.run_dir(case, run) / "assembled.json"
    asm = _read(p)
    q = question(case)
    if q.get("night_desk"):                        # the K-ville number is its model's own; nothing stands in for it
        return []
    rows = {e.get("event"): e for e in asm.get("events") or []}
    missing = [e["id"] for e in q.get("events") or [] if (rows.get(e["id"]) or {}).get("p_team") is None]
    if not missing:
        return []
    odds, quick = own_odds(case, run), quick_odds(case)
    done = []
    for eid in missing:
        row = rows.setdefault(eid, {"event": eid, "p_base": None, "moves": []})
        if eid in odds:
            o = odds[eid]
            row |= {"p_team": o["p"], "basis": "forecasters", "label": "the forecasters' own estimate", "voices": o["n"]}
        elif eid in quick:
            row |= {"p_team": quick[eid], "basis": "quick_take", "label": "from the quick take"}
        else:
            continue
        done.append(eid)
    if done:
        asm["events"] = [rows[e["id"]] for e in q["events"] if e["id"] in rows]
        _write(p, asm)
    return done


# ---- the draft ------------------------------------------------------------------------------------

def _title(case: str) -> str:
    t = str(question(case).get("question") or "").strip().rstrip("?")
    return f"# {t[:1].upper() + t[1:]}?" if t and not re.search(r"\d", t) else "# Your briefing"


def draft(case: str, run: str) -> None:
    """A plain skeleton: the title, one slot above the fold and one below."""
    from bb import skeleton
    rdir = bbcase.run_dir(case, run)
    text = "\n".join([_title(case), "", skeleton.slot("the answer to his question as he asked it, first; then why"), "",
                      skeleton.FOLD, "", skeleton.slot("the forecasters' argument, what they disagreed on, and what is missing")]) + "\n"
    for name in ("draft.md", "skeleton.md"):
        atomic_write(rdir / name, text.encode())
    if not (rdir / "factsheet.md").is_file():
        atomic_write(rdir / "factsheet.md", ("# Fact sheet\n\n" + "\n".join(number_lines(case, run)) + "\n").encode())


def number_lines(case: str, run: str) -> list[str]:
    """One sentence for each event with a number, in codes: what it is the chance of, where, and the chance."""
    from bb import events, pushwords
    rows = {e.get("event"): e for e in _read(bbcase.run_dir(case, run) / "assembled.json").get("events") or []}
    out = []
    for e in sorted(question(case).get("events") or [], key=lambda e: not e.get("asked")):
        r = rows.get(e["id"]) or {}
        if r.get("p_team") is None:
            continue
        at = pushwords.place(events.counted_at(e) or (e.get("place") or {}).get("name"))
        where = "" if not at or re.search(r"\d", at) else f" at {at}"
        tail = {"forecasters": " (the forecasters' own estimate)", "quick_take": " (from the quick take)"}.get(r.get("basis") or "", "")
        out.append(f"{{{{ref:q-{e['id']}.line|line}}}}{where}: {{{{ref:asm-{e['id']}.p_team|pctword}}}}{tail}.")
    return out


def _wordy(text: str) -> str:
    """Only the sentences with no typed number or odds word, so a memo's own words can be shown as they are."""
    from bb import lint
    return lint.quick(re.sub(r"\s+", " ", str(text or "")).strip(), "none", None)[0]


def plain(case: str, run: str) -> str:
    """A whole briefing with nobody to write it: the numbers, then what each forecaster concluded."""
    from bb import skeleton
    ms = memos(case, run)
    said = []
    for seat, m in ms.items():
        try:
            w = _wordy(m.get("bottom_line"))
        except Exception:  # noqa: BLE001
            w = ""
        if w:
            said.append((seat, w))
    nums = number_lines(case, run)
    lead = next((w for s, w in said if s not in ("red-team", "wildcard")), None)
    top = ([lead] if lead else []) + ([" ".join(nums)] if nums else [])
    if not top:
        top = ["The forecasters' notes and the computer models both failed this time, so this briefing has no new answer. "
               "The quick take you already have is the best one so far."]
    below = [f"- {s.replace('-', ' ').capitalize()}: {w}" for s, w in said] or ["No forecaster's notes could be read."]
    return "\n\n".join([_title(case), *top, skeleton.FOLD, "**What each forecaster concluded**\n" + "\n".join(below)]) + "\n"


def _errors(text: str, case: str, run: str) -> list[dict]:
    from bb import lint
    return [e for e in lint.check_draft(text, case, run) if e["kind"] not in lint.WARN_KINDS]


def repair(case: str, run: str) -> list[str]:
    """Make draft.md publishable."""
    from bb import lint, skeleton
    rdir = bbcase.run_dir(case, run)
    path, did = rdir / "draft.md", []
    try:
        text = path.read_text()
    except OSError:
        text = ""
    text = skeleton.SLOT.sub("", text)
    try:
        bad = {e["at"] for e in lint.check(text, case, run) if e["kind"] not in lint.WARN_KINDS}
        out, last = [], 0
        for a, b in lint.sentences(text):
            if any(a <= x < b for x in bad):
                out.append(text[last:a])
                did.append("removed: " + " ".join(text[a:b].split())[:160])
                last = b
        text = "".join(out) + text[last:]
        own = re.sub(r"(?m)^#.*$", "", text).strip()
        if len(own) < 40:                          # nothing of the writer's is left: the forecasters' own words say more
            raise ValueError("no prose left")
        if any(e["kind"] == "code_line" for e in _errors(text, case, run)):       # a line of code's own was edited: it comes back
            for frag in skeleton.missing_code(text, (rdir / "skeleton.md").read_text()):
                text = f"{frag}\n\n{text}" if frag.startswith("# ") else text.rstrip() + f"\n\n{frag}\n"
                did.append("put back: " + frag[:120])
        if any(e["kind"] in ("headline", "asked", "unlabelled") for e in _errors(text, case, run)):
            top, fold, rest = text.partition(f"\n{skeleton.FOLD}")
            top = re.sub(r"[^\n.]*\{\{ref:asm-[^}]*\.p_team\|[^\n]*", "", top) if any(
                e["kind"] in ("unlabelled",) for e in _errors(text, case, run)) else top
            text = top.rstrip() + "\n\n" + " ".join(number_lines(case, run)) + "\n" + fold + rest
            did.append("stated the numbers he asked for")
        text = re.sub(r"\n{3,}", "\n\n", re.sub(r"(?m)^[-*] *$\n?", "", text)).strip() + "\n"
        body = [ln for ln in text.split(f"\n{skeleton.FOLD}")[0].splitlines() if ln.strip() and not ln.startswith("# ")]
        ok = bool(body) and not _errors(text, case, run)
    except Exception as x:  # noqa: BLE001 - an unfixable draft is replaced whole
        ok, did = False, did + [f"{type(x).__name__}: {str(x)[:80]}"]
    if not ok:
        text, did = plain(case, run), did + ["code wrote the briefing from the forecasters' notes"]
        atomic_write(rdir / "skeleton.md", (f"{_title(case)}\n").encode())
    if path.is_file():
        atomic_write(rdir / "draft.refused.md", path.read_bytes())
    atomic_write(path, text.encode())
    return did


def briefing(case: str, run: str) -> None:
    """briefing.md whatever happens: the draft rendered, else code's plain one, else the bare numbers."""
    from bb import render
    rdir = bbcase.run_dir(case, run)
    text = None
    for own in (True, False):                      # the writer's draft if it passes its checks, else code's own words
        try:
            src = (rdir / "draft.md").read_text() if own else plain(case, run)
            if own and _errors(src, case, run):
                continue
            text = render.render(src, case, run)[0]
            break
        except Exception:  # noqa: BLE001
            continue
    if text is None:
        rows = {e.get("event"): e.get("p_team") for e in _read(rdir / "assembled.json").get("events") or []}
        lines = [f"{render.phrase(e)[:1].upper() + render.phrase(e)[1:]}: {render.word(render.display_pct(rows[e['id']]))} "
                 f"({render.display_pct(rows[e['id']])}%)." for e in question(case).get("events") or [] if rows.get(e["id"]) is not None]
        text = f"{_title(case)}\n\n" + (" ".join(lines) or "This briefing has no new answer. The quick take you already have is the best one so far.") + "\n"
    atomic_write(rdir / "briefing.md", text.encode())
