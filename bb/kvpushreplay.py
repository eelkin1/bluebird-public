"""K-ville outlook push rules replayed against the real grace labels (level 2.6; JC-33 part 2).

The two seasons with real grace labels (`data/kville/history/derived/kville_nights_labels_v2.csv`,
2024-25 and 2025-26, label at the shift start). For each labelled evening, what the 4:22 pm outlook
push would have said:

- tonight: the shipped night-1 model's 16:22 number from the level 2.3 replay
  (`data/backtest/ecall/ecall.json` → replay 16:22; fitted on every winter, so in-sample);
- nights 2-7: the shipped nights 2-7 model's number (`data/backtest/lead/fit/predictions.csv`,
  checkpoint s, p_shipped; leave-one-winter-out).

Scored: tonight's number (Brier, in-sample for night 1; how often "under 20%" and "over 80%" nights were graced), and the
swap advice rule (`bb.alert.swap_advice`: leads 2-4, gap of at least the preference margin). The
replay has no shift schedule from those seasons, so every ordered pair of labelled nights in the
window with a big enough gap is a would-be swap: right if the higher night was graced and the lower
was not, wrong if the reverse, no difference otherwise.

    python -m bb.kvpushreplay [--write]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, timedelta

from bb import config

LABELS = "data/kville/history/derived/kville_nights_labels_v2.csv"
ECALL = "data/backtest/ecall/ecall.json"
LEAD = "data/backtest/lead/fit/predictions.csv"
OUT = "data/tripwire/kville_push_replay.json"


def labels() -> dict[str, int]:
    with open(config.ROOT / LABELS) as f:
        return {r["night_ET"]: int(r["label_product_shift"]) for r in csv.DictReader(f)
                if r["label_product_shift"] in ("0", "1")}


def tonight() -> dict[str, float]:
    e = json.loads((config.ROOT / ECALL).read_text())
    return {n["night"]: float(n["p"]) for n in e["replay"]["16:22"]["nights"]}


def leads() -> dict[tuple[str, int], float]:
    with open(config.ROOT / LEAD) as f:
        return {(r["night"], int(r["lead"])): float(r["p_shipped"]) for r in csv.DictReader(f)
                if r["checkpoint"] == "s"}


def score(lab: dict[str, int], t: dict[str, float], ld: dict[tuple[str, int], float],
          margin: float, lo: int, hi: int) -> dict:
    tn = [(t[n], y) for n, y in lab.items() if n in t]
    brier = sum((p - y) ** 2 for p, y in tn) / len(tn) if tn else None
    low = [y for p, y in tn if p < 0.20]
    high = [y for p, y in tn if p > 0.80]
    right = wrong = same = 0
    examples = []
    pairs: dict[tuple[str, str], str] = {}
    for ev in sorted(lab):                       # each labelled evening
        e = date.fromisoformat(ev)
        win = []
        for L in range(lo, hi + 1):
            n = (e + timedelta(days=L - 1)).isoformat()
            if n in lab and (n, L) in ld:
                win.append((n, L, ld[(n, L)], lab[n]))
        for a in win:
            for b in win:
                if b[2] - a[2] >= margin - 1e-9:
                    if b[3] == 1 and a[3] == 0:
                        right += 1
                        pairs[(a[0], b[0])] = "right"
                    elif a[3] == 1 and b[3] == 0:
                        wrong += 1
                        pairs[(a[0], b[0])] = "wrong"
                        examples.append({"evening": ev, "shift": a[0], "suggested": b[0],
                                         "p_shift": a[2], "p_suggested": b[2]})
                    else:
                        same += 1
                        pairs.setdefault((a[0], b[0]), "same")
    return {"evenings_labelled": len(lab), "tonight_scored": len(tn),
            "tonight_brier": round(brier, 4) if brier is not None else None,
            "under_20": {"nights": len(low), "graced": sum(low)},
            "over_80": {"nights": len(high), "graced": sum(high)},
            "swap": {"margin": margin, "leads": [lo, hi], "right": right, "wrong": wrong,
                     "distinct_pairs": {k: sum(1 for v in pairs.values() if v == k) for k in ("right", "wrong", "same")},
                     "no_difference": same, "wrong_examples": examples[:5]},
            "pushes": {"per_evening": 1, "evenings": len(lab)}}


def run() -> dict:
    prefs = config.load("preferences")
    oc = config.load("alerts")["kville"]["outlook"]
    margin = prefs["kville"]["swap_margin_points"] / 100.0
    lo, hi = oc["swap_leads"]
    return score(labels(), tonight(), leads(), margin, lo, hi)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.kvpushreplay", description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    res = run()
    print(json.dumps(res, indent=1))
    if a.write:
        (config.ROOT / OUT).write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
