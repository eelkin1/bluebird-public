"""Big misses and their one-line explanation on the next morning's card (level 5.3 segments 8 and 11, JC-186).

Files: reports/misses/<slug>.json, one per miss: {event, issuer, said_p, happened, value, units, wording, found_utc,
explanation?}. The morning run adds a Now-tab card `now/miss/<slug>` (hidden after 36 hours).

    python -m bb.misses find [--now UTC]                (writes new miss files; prints them)
    python -m bb.misses explain --event EVENT --text "..."   (the Scorekeeper's line, via its memo)
    python -m bb.misses cards --batch FILE --slot SLOT  (adds the cards for misses found in the last 36 h)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import cards, config, ledger, scoring, units

THRESHOLD = 0.30
WINDOW_H = 36
TZ = "America/New_York"
HEADLINE = {("desk", "desk_team", "start"), ("desk", "desk_team", "asked"), ("kville", "bb_baseline", "evening"),
            ("card", "watch_card", "start")}
OUT = Path("reports/misses")
DIGIT = re.compile(r"\d")


def _dir(root: Path | None = None) -> Path:
    return (root or config.ROOT) / OUT


def slug(event: str) -> str:
    s = re.sub(r"[^a-z0-9_.-]+", "-", event.lower()).strip("-")
    return s[:64] or "miss"


def _town(pid: str, root: Path) -> str:
    """The name of a card's place"""
    from bb import plans
    name = ((plans.read_registry(root).get(pid) or {}).get("place") or {}).get("name")
    return name or pid.upper()


def _wording(cases: Path, event: str, row: dict) -> str:
    if row["family"] == "kville":
        return f"grace at your shift start on the night of {row['date']}"
    if row["family"] == "card":
        return f"{row.get('group')} at {_town(row.get('place', ''), cases.parent)} from {row['date']}"
    case, eid = event.split(":", 1)
    q = cases / case / "question.json"
    if q.is_file():
        for ev in json.loads(q.read_text()).get("events", []):
            if ev["id"] == eid and ev.get("wording"):
                return ev["wording"].rstrip(".")
    return event


def find(now: datetime, root: Path | None = None) -> list[dict]:
    """New misses (not already on file) among outcomes recorded in the last WINDOW_H hours."""
    base = root or config.ROOT
    lines = ledger.read(base / "ledger") + scoring.guidance_lines(base / "ledger")
    binary, _ = scoring.items(lines, base / "cases")
    recorded = {}
    for ln in lines:
        if ln.get("kind") == "outcome_event":
            recorded[ln["event"]] = ln
        elif ln.get("kind") == "outcome_call" and ln.get("checkpoint") == "s":
            recorded[f"kville:{ln['night']}"] = ln
    out, d = [], _dir(base)
    for r in binary:
        if (r["family"], r["issuer"], r["checkpoint"]) not in HEADLINE or abs(r["p"] - r["y"]) < THRESHOLD:
            continue
        o = recorded.get(r["event"])
        if not o or not o.get("written_utc"):
            continue
        w = cards.parse_utc(o["written_utc"], "w")
        if w < now - timedelta(hours=WINDOW_H) or w > now:   # only outcomes on file at `now` (replays look back)
            continue
        if (d / f"{slug(r['event'])}.json").exists():
            continue
        out.append({"event": r["event"], "issuer": r["issuer"], "family": r["family"], "said_p": round(r["p"], 4),
                    "happened": bool(r["y"]), "value": o.get("value"), "units": o.get("units"),
                    "wording": _wording(base / "cases", r["event"], r), "found_utc": cards.utc_text(now),
                    "outcome_written_utc": o["written_utc"], "made_utc": r.get("made_utc"), "value_note": o.get("reason"),
                    "lead_h": r.get("lead_h")})
    return out


def save(misses: list[dict], root: Path | None = None) -> list[Path]:
    d = _dir(root)
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    for m in misses:
        p = d / f"{slug(m['event'])}.json"
        p.write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
        paths.append(p)
    return paths


def explain(event: str, text: str, root: Path | None = None) -> Path:
    """File the Scorekeeper's one line. Code writes the numbers, so the line has none."""
    p = _dir(root) / f"{slug(event)}.json"
    if not p.is_file():
        raise ValueError(f"no miss on file for {event}")
    t = " ".join(text.split())
    if not t or DIGIT.search(t) or len(t) > 160:
        raise ValueError("the explanation must be one line, at most 160 characters, with no digits")
    m = json.loads(p.read_text())
    m["explanation"] = t
    p.write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    return p


def _value_text(m: dict) -> str:
    kind = {"K": "temperature", "m": "length", "m/s": "speed"}.get(m.get("units") or "")
    if m.get("value") is None or kind is None:
        return ""
    if kind == "length" and m["value"] == 0:
        return ""
    if kind == "speed" and str(m.get("value_note") or "").startswith("no gust reported"):
        return f" (no gust reported; the wind peaked at {units.render(m['value'], kind)})"
    return f" ({units.render(m['value'], kind)})"


def said_when(m: dict) -> str:
    """"""
    if not m.get("made_utc"):
        return ""
    t = cards.parse_utc(m["made_utc"], "made").astimezone(ZoneInfo(TZ))
    day = f"{t:%a} {t.day} {t:%b}"
    lead = m.get("lead_h")
    if lead is None:
        return f"on {day}"
    if lead < 0:
        return f"on {day}, after it began"
    if lead < 20:
        return f"on {day}, hours ahead"
    n = round(lead / 24)
    return f"on {day}, {'a day' if n <= 1 else f'{n} days'} ahead"


def card(m: dict, slot: str, now: datetime) -> dict:
    pct = min(100, max(0, round(m["said_p"] * 100)))
    did = "it happened" if m["happened"] else "it didn't happen"
    when = said_when(m)
    verdict = f"Missed: {when + ', ' if when else ''}we gave {pct}% to \u201c{m['wording']}\u201d, and {did}{_value_text(m)}."
    if m.get("explanation"):
        why = "Why: " + m["explanation"]
    elif m.get("unclear"):
        why = "Why: unclear so far: " + m["unclear"]
    else:
        why = "Why: not explained yet."
    return cards.validate_card({
        "card_id": f"now/miss/{slug(m['event'])}", "version": cards.CONTRACT_VERSION, "issued_utc": cards.utc_text(now),
        "stale_after_utc": cards.utc_text(now + timedelta(hours=WINDOW_H)), "desk_version": cards.desk_version(),
        "writer": slot, "model_runs": [],
        "payload": {"title": verdict, "why": why, "hide_after_utc": cards.utc_text(now + timedelta(hours=WINDOW_H)),
                    "kind": "miss", "event": m["event"]}})


def recent(now: datetime, root: Path | None = None) -> list[dict]:
    d = _dir(root)
    out = []
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        m = json.loads(p.read_text())
        if cards.parse_utc(m["found_utc"], "found") >= now - timedelta(hours=WINDOW_H):
            out.append(m)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.misses", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find")
    f.add_argument("--now")
    e = sub.add_parser("explain")
    e.add_argument("--event", required=True)
    e.add_argument("--text", required=True)
    c = sub.add_parser("cards")
    c.add_argument("--batch", type=Path, required=True)
    c.add_argument("--slot", required=True)
    c.add_argument("--now")
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "now") if getattr(a, "now", None) else datetime.now(timezone.utc)
    try:
        if a.cmd == "find":
            ms = find(now)
            save(ms)
            for m in ms:
                print(f"miss: {m['event']} said {m['said_p']:.0%}, happened={m['happened']}")
            if not ms:
                print("misses: none new")
        elif a.cmd == "explain":
            print(f"explained: {explain(a.event, a.text)}")
        else:
            ms = recent(now)
            for m in ms:
                cards.add_to_batch(a.batch, card(m, a.slot, now))
            print(f"misses: {len(ms)} cards")
    except (ValueError, cards.Invalid) as exc:
        print(f"bb misses: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
