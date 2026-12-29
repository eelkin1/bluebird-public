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
SNOW = "snow_depth_new"
# A Standing Watch group as an event, so it is worded like every other push. The rest (severe storms, heat, tropical,
# a model shift, NWS products) keep their own words.
GROUP_VAR = {"snow": (SNOW, ">="), "snow_major": (SNOW, ">="), "wind": ("wind_gust", ">="),
             "cold": ("air_temperature", "<="), "rain": ("precip_amount", ">="), "ice": ("ice_accretion", ">="),
             "ice_hi": ("ice_accretion", ">=")}


def group_line(group: str) -> float | None:
    hz = config.load("tripwires")["hazards"]
    return {"snow": lambda: min(hz["snow"]["event_m"].values()), "snow_major": lambda: min(hz["snow_major"]["event_m"].values()),
            "wind": lambda: hz["wind"]["event_gust_ms"], "cold": lambda: hz["cold"]["event_min_k"],
            "rain": lambda: hz["rain"]["event_24h_m"], "ice": lambda: 0.000254, "ice_hi": lambda: 0.00254
            }.get(group, lambda: None)()


def watch_line(group: str) -> str | None:
    """What a Standing Watch number is a chance of, amount included ("gusts of 45 mph or more")."""
    from bb import render
    if group not in GROUP_VAR or group_line(group) is None:
        return None
    var, op = GROUP_VAR[group]
    return render.phrase({"variable": var, "threshold": {"op": op, "value": group_line(group)}})


def rain_line(amount_m: float) -> str:
    from bb import render
    return render.phrase({"variable": GROUP_VAR["rain"][0], "threshold": {"op": ">=", "value": amount_m}}) + " in all"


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
    watch = [{"group": t["group"], "date": t["date"], "p": t.get("p"), "line": watch_line(t["group"])}
             for t in rec.get("trips") or [] if t.get("place") == plan_id and t.get("p") is not None]
    storms = [{"first": c["storm"].get("first", c["first"]), "last": c["storm"].get("last", c["last"]), "p": c["storm"]["odds"][0]["p"],
               "line": rain_line(c["storm"]["odds"][0]["m"]), "used": c["storm"].get("used") or [], "tested": bool(c["storm"].get("tested"))}
              for c in rec.get("cards") or [] if c.get("place") == plan_id and c.get("storm") and c["storm"].get("odds")]
    return {"plan_id": plan_id, "screen": rec.get("run"), "screen_utc": rec.get("at_utc"), "storms": sorted(storms, key=lambda r: r["first"]),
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
    if not data["days"] and not data["stay"] and not data["watch"] and not data["storms"]:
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
