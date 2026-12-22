"""Each control is a tap in the `taps` collection; the latest tap wins.

    python -m bb.appstate --listing-dir out/taps/taps [--out out/appstate.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import cards, config


def _cfg() -> dict:
    return config.load("kville")["controls"]


def _latest(taps: list[dict], kind: str) -> list[dict]:
    return sorted((t for t in taps if t["kind"] == kind), key=lambda t: (t["tapped_utc"], t["tap_id"]))


def state(taps: list[dict], now: datetime | None = None, cfg: dict | None = None,
          sheet: dict[str, str] | None = None, sheet_times: dict[str, str] | None = None) -> dict:
    """Current control state from valid taps."""
    now = now or datetime.now(timezone.utc)
    cfg = cfg or _cfg()
    shifts: dict[str, dict] = {d: {"shift": v, "source": "sheet"} for d, v in (sheet or {}).items()}
    for t in _latest(taps, "shift"):
        changed = (sheet_times or {}).get(t["day"])
        if t["day"] in (sheet or {}) and changed and changed > t["tapped_utc"]:
            continue
        shifts[t["day"]] = {"shift": t["shift"], "source": "tap"}
    paused_until = None
    pauses = _latest(taps, "pause_pushes")
    if pauses and pauses[-1]["value"]:
        until = cards.parse_utc(pauses[-1]["tapped_utc"], "tapped_utc") + timedelta(hours=cfg["pause_hours"])
        paused_until = cards.utc_text(until) if until > now else None
    graced: dict[str, dict] = {}       # level 4.1: the ladder stops after a grace tap (addendum 3.5)
    for t in _latest(taps, "grace"):
        for night in t.get("nights") or []:
            graced[night] = {"value": t.get("value") is True, "called_utc": t.get("called_utc"),
                             "until_utc": t.get("until_utc")}
    seasons = _latest(taps, "tenting_season")
    tenting = seasons[-1]["value"] if seasons else bool(cfg["tenting_default"])
    limits = _latest(taps, "push_limit")
    return {**({"push_limit": {k: limits[-1][k] for k in ("n", "tapped_utc")}} if limits else {}),
            "as_of_utc": cards.utc_text(now),
            "shifts": {d: v["shift"] for d, v in sorted(shifts.items())},
            "shift_sources": {d: v["source"] for d, v in sorted(shifts.items())},
            "paused_until_utc": paused_until, "pushes_paused": paused_until is not None,
            "tenting": tenting, "tenting_source": "tap" if seasons else "default",
            "grace_nights": sorted(n for n, g in graced.items() if g["value"]),
            "grace": {n: g for n, g in sorted(graced.items()) if g["value"]}}


def is_night_shift(st: dict, night: str) -> bool:
    """"""
    return st["shifts"].get(night) == "night"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.appstate", description=__doc__.splitlines()[0])
    ap.add_argument("--listing-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=Path("out/appstate.json"))
    args = ap.parse_args(argv)
    valid, rejected = cards.sort_taps(cards.load_listing_dir(args.listing_dir))
    for r in rejected:
        print(f"tap rejected: {r['reason']}", file=sys.stderr)
    from bb import plans
    st = state(valid, sheet=plans.sheet_shifts(), sheet_times=plans.sheet_changes())
    cards.write_json(args.out, st)
    print(json.dumps(st, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
