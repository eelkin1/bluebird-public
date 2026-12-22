"""The framed question (`cases/<id>/question.json`, level 3.1).

Checked against `schemas/question.json` (via `bb.schemalite`), then:
- event ids are unique, and each window ends after it starts;
- a station place names its station; a route place lists its waypoints; a point place has
  lat and lon or a station;
- the quick tier may have no seat questions; standard and full need at least one;
- seat names are roster-style (lowercase, hyphens).

    python -m bb.question check cases/<id>/question.json

prints {"ok": ..., "errors": [...]}; exit 0 valid, 1 invalid, 2 unreadable. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import events, schemalite  # noqa: E402

SEAT = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def unnumbered(q: dict) -> list[str]:
    """Events no code path can put a number on (they go in words only), as 'E2: why'."""
    out = []
    for ev in q.get("events", []):
        try:
            events.classify(ev)
        except (events.EventError, KeyError) as e:
            out.append(str(e))
    return out


def check(q) -> list[str]:
    errs = schemalite.check(q, schemalite.load("question.json"))
    if errs or not isinstance(q, dict):
        return errs
    ids = [e["id"] for e in q["events"]]
    if len(set(ids)) != len(ids):
        errs.append("$.events: duplicate event id")
    for i, ev in enumerate(q["events"]):
        p = f"$.events[{i}]"
        w = ev["window"]
        if _t(w["end_utc"]) <= _t(w["start_utc"]):
            errs.append(f"{p}.window: ends before it starts")
        pl = ev["place"]
        if pl["kind"] == "station" and "station" not in pl:
            errs.append(f"{p}.place: a station place names its station")
        if pl["kind"] == "route" and "waypoints" not in pl:
            errs.append(f"{p}.place: a route lists its waypoints")
        if pl["kind"] == "point" and "station" not in pl and not ("lat" in pl and "lon" in pl):
            errs.append(f"{p}.place: a point needs lat and lon or a station")

    bad = unnumbered(q)
    if bad and len(bad) == len(q["events"]):   # JC-93: at least one event the code can number
        errs += [f"$.events: no event has a code number ({'; '.join(bad)}); reframe at least one as "
                 "a kind in config/events.yaml (temperature, snow, rain total, ice, wind)"]
    for seat in q["seat_questions"]:
        if not SEAT.fullmatch(seat):
            errs.append(f"$.seat_questions: {seat!r} is not a seat name")
    if q["tier"] != "quick" and not q["seat_questions"]:
        errs.append("$.seat_questions: a standard or full case asks at least one seat")
    return errs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.question")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").add_argument("question")
    a = ap.parse_args(argv)
    try:
        q = json.loads(Path(a.question).read_text())
    except (OSError, ValueError) as e:
        print(json.dumps({"ok": False, "errors": [f"unreadable: {e}"]}))
        return 2
    errs = check(q)
    words_only = [] if errs else unnumbered(q)
    print(json.dumps({"ok": not errs, "errors": errs, "words_only": words_only}, indent=1))
    return 0 if not errs else 1


if __name__ == "__main__":
    raise SystemExit(main())
