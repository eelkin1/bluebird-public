"""    python -m bb.told --case CASE [--now UTC]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):  # pragma: no cover
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import cards, config, output, runmeta  # noqa: E402
from bb import case as bbcase  # noqa: E402

SCREEN_DIRS = ("watch/runs", "watch/refresh")


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def latest_screen(plan_id: str, now: datetime, root: Path | None = None) -> dict | None:
    """The newest morning or hourly screen, written at or before `now`, that has rows for the plan."""
    root = root or config.ROOT
    best = None
    for d in SCREEN_DIRS:
        for p in sorted((root / d).glob("*.json")) if (root / d).is_dir() else []:
            try:
                rec = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            at = rec.get("at_utc")
            if not at or _utc(at) > now:
                continue
            has = any(r.get("place") == plan_id for r in (rec.get("trip_days") or []) + (rec.get("trips") or []))
            if has and (best is None or at > best["at_utc"]):
                best = rec
    return best


def numbers(plan_id: str, rec: dict) -> dict:
    """The trip card's day-by-day and whole-stay snow odds (1 in, and 4 in in a day) and the Standing
    Watch heads-up odds for the plan's place, as the screen computed them."""
    days, stay = [], None
    for r in rec.get("trip_days") or []:
        if r.get("place") != plan_id:
            continue
        row = {"date": r["date"], "p_1in": r.get("snow_lo"), "p_4in": r.get("snow_hi")}
        if r["date"] == "stay":
            stay = row
        else:
            days.append(row)
    watch = [{"group": t["group"], "date": t["date"], "p": t.get("p")}
             for t in rec.get("trips") or [] if t.get("place") == plan_id and t.get("p") is not None]
    return {"plan_id": plan_id, "screen": rec.get("run"), "screen_utc": rec.get("at_utc"),
            "days": sorted(days, key=lambda r: r["date"]), "stay": stay,
            "watch": sorted(watch, key=lambda r: (r["date"], r["group"]))}


def save(case_id: str, now: datetime | None = None) -> str | None:
    """Write the numbers as a bb output in the case; returns its ref, or None when the question has no
    plan or no screen covers it."""
    now = now or datetime.now(timezone.utc)
    q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    plan = q.get("plan_id")
    if not plan:
        return None
    rec = latest_screen(plan, now)
    if rec is None:
        return None
    data = numbers(plan, rec)
    if not data["days"] and not data["stay"] and not data["watch"]:
        return None
    r = output.Record(command="bb told", source=f"Standing Watch screen {rec.get('run')}",
                      retrieved_utc=now, data=data, run=runmeta.current(now=now),
                      model_run_utc=_utc(rec["at_utc"]))
    ref, _ = output.save(r, case_id)
    return ref


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb told", description=__doc__.splitlines()[0])
    ap.add_argument("--case", required=True)
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "now") if a.now else None
    ref = save(a.case, now)
    print(f"told-{ref}" if ref else "nothing told for this case")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
