"""`bb gate`: does the K-ville night desk convene tonight? (level 3.2; used from level 4.4)

    bb gate [--night-type TYPE]

reads `out/grace.json` (nights with lead, number_a and, when known, shift); prints
{"open": bool, "reasons": [...]}. If the record can't be read the gate stays closed and says so
(no desk run without a baseline to argue from, section 7); exit 1 so the run's heartbeat flags it.
Pure code: `decide` is what the dispatcher calls.

`replay` runs the gate on the backtest's past nights (out-of-fold by-2-am odds at issuance for
tonight and leads 2-3, and the archive night type, which is hindsight) and reports how often the
desk would have convened and on which nights.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

from bb import config


def _cfg() -> dict:
    return config.load("kville")["night_desk_gate"]


def decide(nights: list[dict], night_type: str | None, cfg: dict | None = None) -> dict:
    """nights: [{"lead": 1.., "p": grace odds or None}]; lead 1 is tonight."""
    cfg = cfg or _cfg()
    lo, hi = cfg["band"]
    reasons = []
    shift_only = cfg.get("shift_nights_only", False)
    for n in sorted(nights, key=lambda n: n["lead"]):
        if n["lead"] > cfg["lookahead_nights"] or n.get("p") is None:
            continue
        if shift_only and n.get("shift") is False:
            continue
        if lo <= n["p"] <= hi:
            reasons.append("tonight's odds in band" if n["lead"] == 1
                           else f"night {n['lead']} odds in band")
    tonight = next((n for n in nights if n["lead"] == 1), None)
    p_t = tonight.get("p") if tonight else None
    tlo, thi = cfg.get("night_type_band", [0.0, 1.0])
    if night_type in cfg["night_types"] and p_t is not None and tlo <= p_t <= thi \
            and not (shift_only and tonight.get("shift") is False):
        reasons.append(f"night type {night_type}")
    gaps = [] if p_t is not None else ["tonight's odds missing"]
    return {"open": bool(reasons), "reasons": reasons, "gaps": gaps}


def from_grace(rec: dict) -> list[dict]:
    return [{"lead": n["lead"], "p": n.get("number_a") if n.get("status") == "ok" else None,
             "shift": n.get("shift")} for n in rec.get("nights", [])]


# ---- replay --------------------------------------------------------------------------------

def _read(p: Path) -> list[dict]:
    with open(p, newline="") as f:
        return list(csv.DictReader(f))


def replay(root: Path | None = None, cfg: dict | None = None) -> dict:
    root = root or config.ROOT / "data" / "backtest"
    cfg = cfg or _cfg()
    nights = {r["night"]: r for r in _read(root / "nights.csv") if r["usable"] == "True"}
    p1 = {r["night"]: float(r["p"]) for r in _read(root / "fit" / "predictions.csv")
          if r["checkpoint"] == "by_2am" and r["variant"] == "A"}
    lead = {}
    for r in _read(root / "lead" / "fit" / "predictions.csv"):
        if r["checkpoint"] == "by_2am":
            lead[(r["night"], int(r["lead"]))] = float(r["p"])
    from datetime import date, timedelta
    rows = []
    for night in sorted(nights):
        if night not in p1:
            continue
        d = date.fromisoformat(night)
        ns = [{"lead": 1, "p": p1[night]}]
        for k in range(2, cfg["lookahead_nights"] + 1):
            later = (d + timedelta(days=k - 1)).isoformat()
            ns.append({"lead": k, "p": lead.get((later, k))})
        g = decide(ns, nights[night]["type"], cfg)
        rows.append({"night": night, "winter": nights[night]["winter"], "type": nights[night]["type"],
                     "p_tonight": p1[night], "open": g["open"], "reasons": g["reasons"],
                     "graced_by_2am": nights[night]["y_krdu_by_2am"] == "1.0"})
    n = len(rows)
    opened = [r for r in rows if r["open"]]
    why = Counter()
    for r in opened:
        for x in r["reasons"]:
            why["night type" if x.startswith("night type") else x] += 1
    by_winter = {}
    for r in rows:
        w = by_winter.setdefault(r["winter"], {"nights": 0, "open": 0})
        w["nights"] += 1
        w["open"] += r["open"]

    def brier(rs):
        return None if not rs else round(sum((r["p_tonight"] - r["graced_by_2am"]) ** 2 for r in rs) / len(rs), 4)

    no_ahead = sum(1 for r in rows if decide([{"lead": 1, "p": r["p_tonight"]}], r["type"], cfg)["open"])
    only_ahead = sum(1 for r in opened if all(x.startswith("night ") and not x.startswith("night type")
                                              for x in r["reasons"]))
    return {"nights": n, "open": len(opened), "open_only_lookahead": only_ahead,
            "open_without_lookahead": no_ahead, "open_rate": round(len(opened) / n, 3) if n else None,
            "reasons": dict(why), "by_winter": by_winter,
            "brier_gated": brier(opened), "brier_not_gated": brier([r for r in rows if not r["open"]]),
            "note": ("all calendar nights (shift nights unknown in the archive); night type is the "
                     "archive's (hindsight); live, it needs a forecast night type (level 4.4)"),
            "rows": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb gate")
    ap.add_argument("--night-type")
    ap.add_argument("--replay", action="store_true")
    a = ap.parse_args(argv)
    if a.replay:
        from bb.output import atomic_write
        rep = replay()
        atomic_write(config.ROOT / "data" / "backtest" / "gate_replay.json",
                     (json.dumps(rep, indent=1) + "\n").encode())
        print(json.dumps({k: v for k, v in rep.items() if k != "rows"}))
        return 0
    p = config.ROOT / "out" / "grace.json"
    try:
        rec = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        print(json.dumps({"open": False, "reasons": [],
                          "gaps": [f"grace record unreadable, desk not convened: {e}"]}))
        return 1
    print(json.dumps(decide(from_grace(rec), a.night_type)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
