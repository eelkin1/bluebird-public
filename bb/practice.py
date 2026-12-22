"""The scoring run once over the forecasters' practice memos (step 4 P1 segment 8): a test of the plumbing, not of skill.

    python -m bb.practice [--write]      (reports/scorecard/practice.json and practice.md)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from bb import btscore, cards, config, events, grib, outcomes, scoring

OUT = Path("reports/scorecard")
WHAT = "A test of the scoring, not of the forecasters: too few memos give a number, on too few days, to say anything about skill."


def _json(p: Path) -> dict:
    return json.loads(p.read_text()) if p.exists() else {}


def baseline(case: Path) -> dict[str, float]:
    """Event -> the computer models' chance saved with the case (snow events: the members' share)."""
    b = _json(case / "runs" / "baseline.json")
    out = {k: v["p"] for k, v in (_json(case / "runs" / "baseline_inputs.json").get("snow") or {}).items() if v.get("p") is not None}
    return out | {e["event"]: e["p_base"] for e in b.get("events", []) if e.get("p_base") is not None}


def run(root: Path, now: datetime, get=grib.http_get) -> dict:
    kept: dict[str, bytes] = {}

    def once(url, rng=None):
        if url not in kept:
            kept[url] = get(url, rng)
        return kept[url]

    rows, open_, memos, with_p = [], [], 0, 0
    for case in sorted(p for p in (root / "evals" / "frozen").iterdir() if (p / "question.json").exists()):
        base, truth = baseline(case), {}
        for ev in _json(case / "question.json")["events"]:
            try:
                o = outcomes.decide(ev, events.classify(ev), now, once)
            except (events.EventError, KeyError, ValueError, TypeError) as e:
                o = {"status": "unverified", "reason": f"{type(e).__name__}: {e}"}
            truth[ev["id"]] = o
            if not o or o["status"] != "verified" or o.get("hit") is None:
                open_.append({"case": case.name, "event": ev["id"], "why": (o or {}).get("reason") or "not settled yet"})
        for f in sorted((root / "evals" / "results" / "memos").glob(f"{case.name}.*.json")):
            if f.name.endswith(".check.json"):
                continue
            memos += 1
            said = {e["id"]: (e.get("judgment") or {}).get("p") for e in _json(f).get("events", [])}
            with_p += any(p is not None for p in said.values())
            for eid, p in said.items():
                o = truth.get(eid)
                if p is None or not o or o["status"] != "verified" or o.get("hit") is None:
                    continue
                y, b = float(o["hit"]), base.get(eid)
                rows.append({"case": case.name, "event": eid, "seat": f.name[len(case.name) + 1:-5], "p": p, "happened": o["hit"],
                             "score": round(btscore.brier([p], [y]), 4), "models_p": None if b is None else round(b, 4),
                             "models_score": None if b is None else round(btscore.brier([b], [y]), 4)})
    by_seat = {}
    for seat in sorted({r["seat"] for r in rows}):       # the season's own arithmetic (bb.scoring), one block a case
        got = scoring.binary_stats([{"p": r["p"], "y": float(r["happened"]), "block": r["case"]} for r in rows if r["seat"] == seat])
        by_seat[seat] = {k: got[k] for k in ("n_events", "n_cases", "brier")}
    return {"schema": "practice.v1", "by_seat": by_seat, "what": WHAT, "memos": memos, "memos_with_a_number": with_p, "numbers_scored": len(rows),
            "questions_scored": len({(r["case"], r["event"]) for r in rows}), "rows": rows, "not_scored": open_,
            "made_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ")}


def markdown(d: dict) -> str:
    L = ["# Practice memos, scored once", "", f"{d['what']}", "",
         f"{d['memos']} memos; {d['memos_with_a_number']} give a chance; {d['numbers_scored']} chances scored on {d['questions_scored']} questions. "
         "A score is the squared miss: 0 is perfect, 0.25 is a coin flip.", "",
         "| Case | Forecaster | Said | Happened | Score | Computer models | Their score |", "|---|---|---|---|---|---|---|"]
    pc = lambda p: "none" if p is None else f"{100 * p:.0f}%"  # noqa: E731
    for r in d["rows"]:
        L.append(f"| {r['case']} {r['event']} | {r['seat']} | {pc(r['p'])} | {'yes' if r['happened'] else 'no'} | {r['score']:.3f} | "
                 f"{pc(r['models_p'])} | {'none' if r['models_score'] is None else format(r['models_score'], '.3f')} |")
    if d["not_scored"]:
        L += ["", "Questions with no outcome: " + "; ".join(f"{n['case']} {n['event']} ({n['why']})" for n in d["not_scored"]) + "."]
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.practice", description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    d = run(config.ROOT, datetime.now(timezone.utc))
    print(markdown(d))
    if a.write:
        cards.write_json(config.ROOT / OUT / "practice.json", d)
        (config.ROOT / OUT / "practice.md").write_text(markdown(d))
    return 0


if __name__ == "__main__":
    sys.exit(main())
