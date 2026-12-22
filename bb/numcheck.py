"""Typed-number finder, standard library only (level BQ, JC-123 follow-up)."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

PLACEHOLDER = re.compile(r"\{\{ref:(?P<ref>(?:[a-z][a-z0-9]*-)?[A-Za-z0-9]+(?:\.[A-Za-z0-9_]+)*)"
                         r"\|(?P<fmt>[A-Za-z][A-Za-z0-9_]*)\}\}")
JSON_PATH = Path(__file__).resolve().parents[1] / "config" / "lint_numbers.json"


def load_json() -> dict:
    return json.loads(JSON_PATH.read_text())


def bare_digits(text: str, cfg: dict, vague: bool = True) -> list[tuple[int, str]]:
    """(offset, token) for each number typed outside a placeholder: digit runs not covered by an
    allowlisted pattern, any non-ASCII digit or fraction character, and numbers in words. With
    vague=False (seat memos), vague quantities ("a few hours", "half the members") pass."""
    masked = PLACEHOLDER.sub(lambda m: " " * len(m.group(0)), text)
    keep = bytearray(len(masked))
    for p in cfg["allow"]:
        for m in re.compile(p, re.I | re.M).finditer(masked):
            for i in range(m.start(), m.end()):
                keep[i] = 1
    out = []
    for m in re.finditer(r"[0-9]+(?:[.,][0-9]+)*", masked):
        if not all(keep[i] for i in range(m.start(), m.end())):
            out.append((m.start(), m.group(0)))
    i = 0
    while i < len(masked):
        if masked[i] not in "0123456789" and unicodedata.numeric(masked[i], None) is not None:
            j = i
            while j < len(masked) and masked[j] not in "0123456789" and \
                    unicodedata.numeric(masked[j], None) is not None:
                j += 1
            out.append((i, masked[i:j]))
            i = j
        else:
            i += 1
    nw = cfg.get("number_words")
    if nw:
        pats = [re.compile(p, re.I) for p in nw["always"]]
        words = nw["counting"]
        if vague and nw.get("vague"):
            words = "(?:" + nw["counting"] + "|" + nw["vague"] + ")"
        pats.append(re.compile(words + nw["fillers"] + nw["units"], re.I))
        for pat in pats:
            for m in pat.finditer(masked):
                out.append((m.start(), m.group(0)))
    return sorted(set(out))
