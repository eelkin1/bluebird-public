"""Pairs the ledger's shadow issuers (`kville_q_<model>`, event kville_grace_q, from `bb grace`) with
the E_phys truth at S (outcome_phys, checkpoint s) and scores, on the same nights:
- night 1: the shipped WN3 model (S or C) against B;
- nights 2-7: C against B (pooled over leads);
- WeatherNext alone beside both.
"Shown wrong if" C's (or S's) Brier is worse than B's after 20 or more scored nights. Flagged in
the weekly check and revisited after the season, never refitted mid-season.

`python -m bb.wn3check` prints one line per group; exit 0 always (it informs, never gates).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from bb import ledger

MIN_NIGHTS = 20


def _brier(pairs: list[tuple[float, float]]) -> float:
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs)


def check(lines: list[dict]) -> dict:
    truth = {ln["night"]: ln["y"] for ln in lines
             if ln.get("kind") == "outcome_phys" and ln.get("checkpoint") == "s" and ln.get("y") is not None}
    # latest issue per (issuer, night, lead) wins
    q: dict[tuple[str, str, int], dict] = {}
    for ln in lines:
        if ln.get("event") == "kville_grace_q" and ln.get("status") == "ok":
            k = (ln["issuer"], ln["night"], int(ln["lead"]))
            if k not in q or ln["made_utc"] >= q[k]["made_utc"]:
                q[k] = ln
    out = {}
    for group, leads, top in (("night 1", {1}, ("S", "C")), ("nights 2-7", set(range(2, 8)), ("C",))):
        keys = {(n, d) for (_, n, d) in q if d in leads and n in truth}
        for name in top:
            both = [(n, d) for n, d in keys
                    if (f"kville_q_{name}", n, d) in q and ("kville_q_B", n, d) in q]
            if not both:
                continue
            pm = [(q[(f"kville_q_{name}", n, d)]["p_raw"], truth[n]) for n, d in both]
            pb = [(q[("kville_q_B", n, d)]["p_raw"], truth[n]) for n, d in both]
            wn = [(q[("kville_q_wn3_alone", n, d)]["p_raw"], truth[n]) for n, d in both
                  if ("kville_q_wn3_alone", n, d) in q]
            r = {"model": name, "n": len(both), "brier_model": round(_brier(pm), 5), "brier_b": round(_brier(pb), 5),
                 "brier_wn3_alone": round(_brier(wn), 5) if wn else None}
            r["shown_wrong"] = bool(r["n"] >= MIN_NIGHTS and r["brier_model"] > r["brier_b"])
            out[group] = r
            break
    return out


def line(group: str, r: dict) -> str:
    if r["n"] < MIN_NIGHTS:
        verdict = f"{r['n']} scored, needs {MIN_NIGHTS}"
    else:
        verdict = "SHOWN WRONG: worse than B (revisit after the season)" if r["shown_wrong"] else "holding"
    return (f"WeatherNext check, {group}: {r['model']} {r['brier_model']:.4f} vs B {r['brier_b']:.4f}"
            f" on {r['n']} nights ({verdict})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.wn3check")
    ap.add_argument("--root", type=Path, default=ledger.ROOT)
    a = ap.parse_args(argv)
    res = check(ledger.read(a.root))
    if not res:
        print("WeatherNext check: no scored nights yet")
    for g, r in res.items():
        print(line(g, r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
