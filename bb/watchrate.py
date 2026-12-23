"""How often the daily watch cries wolf, and what it misses (step 4 P1 segment 7, JC-P1-6).

Live, from the record:
- **A Heads-up** (the push) counts once per piece of weather. It came true when the weather reached the watch's own line on
  a day the watch named; otherwise it was a false alarm. One not over yet, or with no station record, is neither.
- **A miss** is a day the weather reached that line at a place the watch was looking at, with no Watching card naming that
  day and that weather before that day began. One made that same morning is counted apart (`same_morning`): too late to be a
  warning, but not a miss. Only days the watch had looked at since at least the day before count.
- Snow is one kind of weather whether the line was 1 in or 4 in, so a snow card covers a big snow day.

Two past winters come from the watch's replay (data/tripwire/score.json, reports/tripwire_replay.md), at the lines in force.

    python -m bb.watchrate            (prints both)
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, ledger

GROUPS = {"snow": "snow", "snow_major": "snow", "ice": "ice", "ice_hi": "ice", "wind": "wind", "cold": "cold", "rain": "rain",
          "severe": "storms"}


HOME = {"krdu": "Durham", "kbos": "Boston", "khya": "Cape Cod", "kewr": "New York"}


def _days(a: str, b: str) -> list[str]:
    d, last, out = date.fromisoformat(a), date.fromisoformat(b), []
    while d <= last:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _local_day(utc: str) -> str:
    return datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(ZoneInfo(config.load("dayscore")["tz"])).date().isoformat()


def place_name(pid: str, registry: dict | None = None) -> str:
    """"Boston", "Durham", or the trip's own place; never an id."""
    from bb import whereabouts
    towns = {t["id"]: t["name"] for r, _ in whereabouts.switches() if (t := whereabouts.town(r))}
    return HOME.get(pid) or towns.get(pid) or str(((registry or {}).get(pid) or {}).get("name") or "a place you were headed").split(",")[0]


def heads_ups(root: Path) -> list[dict]:
    """The Heads-up pushes that went out, the first for each piece of weather."""
    out: dict[str, dict] = {}
    for p in sorted((root / "alerts").glob("sw-heads-up-*.json")):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if d.get("kind") != "sw_heads_up" or d.get("status") != "sent" or d.get("mode") != "on" or not d.get("case"):
            continue
        if d["case"] not in out or d["sent_utc"] < out[d["case"]]["sent_utc"]:
            out[d["case"]] = d
    return sorted(out.values(), key=lambda d: d["sent_utc"])


def live(root: Path) -> dict:
    lines = ledger.read(root / "ledger")
    from bb import outcomes
    registry = outcomes._plan_places([])
    truth = {ln["event"]: ln for ln in lines if ln.get("kind") == "outcome_event"}
    cards = [ln for ln in lines if ln.get("kind") == "prediction" and ln.get("issuer") == "watch_card"
             and ln.get("frame", {}).get("group") in GROUPS]
    where = {c["event"][5:]: c["frame"]["place"] for c in cards}
    ups = []
    for d in heads_ups(root):
        o = truth.get(f"card:{d['case']}")
        ups.append({"case": d["case"], "name": place_name(where.get(d["case"], ""), registry), "group": GROUPS.get(d.get("group"), d.get("group")), "sent_utc": d["sent_utc"], "p": d.get("p"),
                    "came": o["hit"] if o and o.get("status") == "verified" else None,
                    "state": "open" if o is None else "unknown" if o.get("status") != "verified" else "over"})
    from bb import scoring
    area: dict[str, str] = {}
    called: dict[str, str] = {}
    for ln in lines:
        f = ln.get("frame") or {}
        if ln.get("issuer") in ("watch_screen", "watch_card", "nws_wind") and f.get("place"):
            a = scoring.storm_area(f)
            area[f["place"]] = a or f["place"]
            if a:
                called.setdefault(a, f["place"])
    covered: dict[tuple, str] = {}               # (area, weather, day) -> the first card that named it
    for c in cards:
        f = c["frame"]
        for d in _days(f["first"], f["last"]):
            k = (area[f["place"]], GROUPS[f["group"]], d)
            covered[k] = min(covered.get(k, "9"), c["made_utc"])
    seen = {ln["event"] for ln in lines if ln.get("kind") == "prediction" and ln.get("issuer") in ("watch_screen", "nws_wind")
            and int(ln.get("lead_days", 0)) >= 1 and ln.get("on_screen") is not False}
    days: dict[tuple, bool] = {}
    for ev, o in truth.items():
        if ev not in seen or o.get("status") != "verified" or o.get("hit") is None:
            continue
        _, place, day, group = ev.split(":")
        if group in GROUPS:
            k = (area.get(place, place), GROUPS[group], day)
            days[k] = days.get(k, False) or bool(o["hit"])
    came = sorted(k for k, hit in days.items() if hit)
    day_made = {k: _local_day(covered[k]) for k in came if k in covered}
    same = [k for k in came if day_made.get(k) == k[2]]
    missed = [k for k in came if day_made.get(k, "9") > k[2]]
    over = [u for u in ups if u["came"] is not None]
    return {"heads_ups": len(ups), "over": len(over), "came": sum(1 for u in over if u["came"]),
            "false_alarms": sum(1 for u in over if not u["came"]), "open": sum(1 for u in ups if u["state"] == "open"),
            "unknown": sum(1 for u in ups if u["state"] == "unknown"), "days_checked": len(days), "dates_checked": len({d for _, _, d in days}), "days_with_weather": len(came),
            "caught": len(came) - len(missed) - len(same), "same_morning": len(same), "missed": [{"place": p, "name": place_name(called.get(p, p), registry), "group": g, "day": d} for p, g, d in missed], "list": ups}


def archive(root: Path) -> list[dict]:
    """"""
    try:
        s = json.loads((root / "data" / "tripwire" / "score.json").read_text())
    except (OSError, ValueError):
        return []
    out = []
    for p in s["home_bases"]:
        v = s["chosen"]["by_place"][p]
        out.append({"place": p, "name": place_name(p), "weeks": s["weeks"], "heads_ups": v["headups"],
                    "came": v["headups_with_event"], "false_alarms": v["headups"] - v["headups_with_event"],
                    "days_with_weather": v["events"], "caught": v["caught"]})
    return out


def main() -> int:
    print(json.dumps({"live": live(config.ROOT), "winters": archive(config.ROOT)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
