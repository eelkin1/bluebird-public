"""The input challenge: a forecaster says "drop this source", code recomputes without it (step 3 C3, 3.2; JC-S3-20).

The forecasters' commonest objection is that one input is wrong ("the European snow looks inflated"). Until now
they could only argue it as a capped move on the whole number. Now they can say it, and code shows both numbers:
the models' start as built, and the same start without the sources they named. The headline keeps the team's
number; the "without" figure is a derived number beside it (the answer record's `derived`), so every surface that
reads the record can say: "Models 85%. The forecasters think that is too high: <why>. Without them: 68%."

Two ways to say it, both accepted:
- structured, in the memo: `drop_sources: [{"source": "ecmwf", "event": "E2", "why": "..."}]` (event optional:
  every snow or rain event when left out);
- plain words, in the memo's bottom line or a move's reason: "drop the European", "leave out the Canadian
  snow", "I don't trust the Blend here", "ignore GEFS". Code maps the words; nothing is refused for its format.
  A negated phrase ("don't drop the European", "no reason to ignore ...") is not a challenge, nor is one taken back
  ("I no longer ask to leave out the American").

Sources: the three ensembles (noaa, ecmwf, canada) and the short-range products (nbm, wpc). Dropping must leave at
least one ensemble; dropping every ensemble is reported, not computed. The recompute is bb.snowstart.combine on what
is left (the same rule as the start), so nothing here makes a number any other way.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from bb import snowstart

SOURCES = {
    "ecmwf": ("european", "ecmwf", "euro", "ec ens", "ifs"),
    "canada": ("canadian", "geps", "gem", "cmc", "canada"),
    "noaa": ("american", "gefs", "noaa", "us ensemble"),
    "nbm": ("national blend", "the blend", "nbm"),
    "wpc": ("wpc",),
}
ENSEMBLES = ("noaa", "ecmwf", "canada")
NAMES = {"noaa": "the American ensemble", "ecmwf": "the European ensemble", "canada": "the Canadian ensemble",
         "nbm": "the National Blend", "wpc": "WPC"}
VERBS = r"(?:drop|dropping|ignore|ignoring|exclude|excluding|leave out|leaving out|throw out|" \
        r"don'?t trust|do not trust|distrust|take out)"
NEG = re.compile(r"\b(?:don'?t|do not|not|no reason to|no need to|shouldn'?t|should not|never)\s+(?:\w+\s+){0,1}$", re.I)
TAKEN_BACK = re.compile(r"\b(?:no longer (?:\w+ )?(?:ask|want|think|propos|suggest|recommend|argu|call|say|believ|see)\w*|withdr[ae]w\w*|(?:take|took|taking) back|"
                        r"dropp(?:ed|ing) (?:my|the|that) (?:ask|request|call|objection|challenge))\b[^.!?;]*$", re.I)
_ALIAS = sorted(((a, s) for s, al in SOURCES.items() for a in al), key=lambda x: -len(x[0]))
_SRC_RE = "|".join(re.escape(a) for a, _ in _ALIAS)
_GAP = r"[^\w;:.!?]+"                    # a word gap that never crosses a clause or sentence end
# verb, then up to six words (e.g. "the European and Canadian snow"), then a source
PHRASE = re.compile(rf"\b{VERBS}\b((?:{_GAP}\w+){{0,6}}?){_GAP}({_SRC_RE})\b"
                    rf"((?:{_GAP}(?:and|&|,|or){_GAP}(?:the{_GAP})?(?:{_SRC_RE})\b)*)", re.I)
# "<source> is the one to drop", "<source> should be left out", "<source> is too low; ignore it"
AFTER = re.compile(rf"\b({_SRC_RE})\b(?![\'’]s)[^.!?;:]{{0,40}}?\b(?:is the one to (?:drop|leave out)|"
                   rf"should be (?:dropped|left out|ignored))\b|\b({_SRC_RE})\b(?![\'’]s)[^.!?;:]{{0,40}};\s*ignore it\b",
                   re.I)
_CYCLE = re.compile(r"\b\d{1,2}\s*z\b", re.I)


def _alias(word: str) -> str | None:
    w = word.lower()
    for a, s in _ALIAS:
        if w == a:
            return s
    return None


def from_text(text: str | None) -> list[str]:
    """Plain words -> the sources a forecaster wants dropped (ordered, unique)."""
    text = text or ""
    out: list[str] = []

    def add(name: str) -> None:
        src = _alias(name)
        if src and src not in out:
            out.append(src)

    for m in PHRASE.finditer(text):
        tail = text[m.end(2):m.end(2) + 6]
        if re.match(r"[\'’]s\b", tail) or re.match(r"\s+runs?\b", tail, re.I):
            continue                        # "the European's help", "the 06Z GEFS run": not a drop of the source
        if _CYCLE.search(m.group(1) or ""):
            continue                        # one cycle named ("excluding the 06Z GEFS"), not the ensemble
        if NEG.search(text[: m.start()]) or TAKEN_BACK.search(text[: m.start()]):
            continue
        add(m.group(2))
        for n in re.findall(rf"({_SRC_RE})", m.group(3) or "", re.I):
            add(n)
    for m in AFTER.finditer(text):
        if NEG.search(text[: m.start()]) or TAKEN_BACK.search(text[: m.start()]):
            continue
        add(m.group(1) or m.group(2))
    return out


def from_memo(memo: dict) -> list[dict]:
    """-> [{"seat", "source", "event" (None = every event), "why", "said": "structured"|"words"}]."""
    seat = memo.get("seat")
    out = []
    structured = memo.get("drop_sources") or ((memo.get("seat_extra") or {}).get("unexpected") or {}).get("drop_sources")
    for d in structured or []:
        if isinstance(d, dict) and d.get("source") in SOURCES:
            out.append({"seat": seat, "source": d["source"], "event": d.get("event"), "why": (d.get("why") or "")[:300],
                        "said": "structured"})
    seen = {(c["source"], None) for c in out}       # said in the memo's own field, with its event: the words repeat it, never widen it
    texts = [memo.get("bottom_line") or ""] + [str(mv.get("why") or mv.get("reason") or "")
                                               for mv in memo.get("moves") or [] if isinstance(mv, dict)]
    for t in texts:
        for s in from_text(t):
            if (s, None) not in seen:
                seen.add((s, None))
                out.append({"seat": seat, "source": s, "event": None, "why": _sentence(t, s), "said": "words"})
    return out


def _sentence(text: str, source: str) -> str:
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if any(a in sent.lower() for a in SOURCES[source]):
            return sent.strip()[:300]
    return text.strip()[:300]


def for_event(challenges: list[dict], event: str) -> list[dict]:
    return [c for c in challenges if c.get("event") in (None, event, "all")]


def without(votes: dict, short: float | None, drop: list[str]) -> tuple[float | None, str | None]:
    """The start recomputed without `drop`. votes: {centre: p}; short: the Blend / WPC share (or None).
    -> (p, None) or (None, why not)."""
    ens = {k: v for k, v in votes.items() if k not in drop and v is not None}
    if not ens:
        return None, "every ensemble dropped: no start without them"
    s = None if ("nbm" in drop or "wpc" in drop) else short
    p, _ = snowstart.combine(ens, s)
    return p, None


def phrase(sources: list[str]) -> str:
    names = [NAMES[s] for s in sources]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def derived(votes: dict, short: float | None, challenges: list[dict], event: str) -> dict | None:
    """The answer record's derived figure for one event, or None when nobody challenged an input."""
    cs = for_event(challenges, event)
    drop = []
    for c in cs:
        if c["source"] not in drop:
            drop.append(c["source"])
    if not drop:
        return None
    p, why = without(votes, short, drop)
    if p is None:
        return None
    seats = sorted({c["seat"] for c in cs if c.get("seat")})
    return {"id": "without:" + "+".join(drop), "measures": f"The models' number without {phrase(drop)}",
            "p": p, "dropped": drop, "seats": seats, "why": [c["why"] for c in cs if c.get("why")][:3]}


def from_run(rdir: Path) -> list[dict]:
    """Every "drop this source" the seats said in a run's last round of memos (round 2 over round 1)."""
    out: list[dict] = []
    for rnd in ("r2", "r1"):
        d = rdir / "memos" / rnd
        files = [f for f in sorted(d.glob("*.json")) if not f.name.endswith(".check.json")] if d.is_dir() else []
        if not files:
            continue
        for f in files:
            try:
                out += from_memo(json.loads(f.read_text()))
            except (OSError, ValueError, AttributeError):
                continue
        break
    return out


def votes_from_inputs(inputs: dict, eid: str, centres: dict) -> tuple[dict, float | None]:
    """A briefing run's baseline inputs -> ({centre: p} for the ensembles, the Blend/WPC share or None)."""
    ens = {}
    s = (inputs.get("snow") or {}).get(eid)
    if s and s.get("p") is not None:
        ens["noaa"] = float(s["p"])
    for k, v in ((inputs.get("snow_families") or {}).get(eid) or {}).items():
        if v.get("p") is not None:
            ens[centres.get(k, k)] = float(v["p"])
    shorts = [float(e["p"]) for e in ((inputs.get("nbm") or {}).get(eid), (inputs.get("wpc") or {}).get(eid))
              if e and e.get("p") is not None]
    return ens, (sum(shorts) / len(shorts) if shorts else None)


def annotate(asm: dict, rdir: Path, inputs: dict, centres: dict) -> dict:
    """bb assemble: each snow or rain event a seat challenged gets `without` (the derived figure above) beside its
    p_base, so the briefing can cite {{ref:asm-E1.without.p|pctword}}. Events with fewer than two ensemble votes in
    the inputs (temperature, wind, a start from history) are left alone."""
    cs = from_run(rdir)
    if not cs:
        return asm
    for e in asm.get("events") or []:
        eid = e.get("event")
        ens, short = votes_from_inputs(inputs, eid, centres)
        if len(ens) < 2:
            continue
        d = derived(ens, short, cs, eid)
        if d:
            e["without"] = d
    return asm


def direction(p_models: float, p_without: float) -> str:
    """'too high' when dropping the sources lowers the number, else 'too low'."""
    return "too high" if p_without < p_models else "too low"
