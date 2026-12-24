"""A raw model is scored as it comes, before Bluebird corrects it. WeatherNext's old forecasts were made again by Google after its
launch (reports/reviews/overfit-yearround.md 1.4), which may flatter it: the card says so wherever it leads.

    python -m bb.modelrecord            (prints the table)
    python -m bb.modelrecord --write    (reports/scorecard/models.json; needed again only when the frame changes)
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

from bb import config, standings

OUT = Path("reports/scorecard/models.json")
KINDS = {"temp_max": "highs", "temp_min": "lows"}


def middle(row: dict) -> dict[str, float] | None:
    """Each model's middle forecast for one day in kelvin; None unless every model has one."""
    from bb import yrscore
    if row["truth"] is None or not row["nbm"] or not row["wn3_hours"]:
        return None
    out = {src: statistics.median(vals.values()) for src, vals in row["members"].items() if vals}
    out |= {"nbm": row["nbm"]["50"], "wn3": yrscore.wn3_day(row["wn3_hours"], row["kind"])["50"]}
    return out if set(out) == set(config.load("deskroom")["scorecard"]["models"]["names"]) else None


def _side(errs: list[float]) -> dict:
    return {"off_k": round(statistics.fmean(map(abs, errs)), 3), "bias_k": round(statistics.fmean(errs), 3), "n": len(errs)}


def cell(rows: list[tuple[dict, dict[str, float]]]) -> dict:
    """One place and season: each model's typical miss, closest first, and whether the first is clearly closer than the second
    (the range of the difference over whole weeks leaves out zero; bb.standings.spread)."""
    near = float(config.load("deskroom")["scorecard"]["models"]["near_k"])
    errs = {m: [(r, p[m] - r["truth"]) for r, p in rows] for m in rows[0][1]}
    ranked = []
    for m, es in errs.items():
        all_ = [e for _, e in es]
        ranked.append({"id": m, **_side(all_), "near_share": round(sum(abs(e) <= near for e in all_) / len(all_), 3),
                       **{name: _side([e for r, e in es if r["kind"] == k]) for k, name in KINDS.items()}})
    ranked.sort(key=lambda x: (x["off_k"], x["id"]))
    a, b = ranked[0]["id"], ranked[1]["id"]
    gap = standings.spread([(r["day"], abs(p[a] - r["truth"]) - abs(p[b] - r["truth"])) for r, p in rows])
    return {"days": len({r["day"] for r, _ in rows}), "forecasts": len(rows), "clear": bool(gap and gap[1] < 0), "gap_k": gap, "models": ranked}


def table(frame: list[dict]) -> dict:
    got = [(r, p) for r in frame if (p := middle(r))]
    out: dict[str, dict] = {}
    for st in sorted({r["station"] for r, _ in got}):
        here = [(r, p) for r, p in got if r["station"] == st]
        out[st] = {"all": cell(here)} | {s: cell([x for x in here if x[0]["season"] == s]) for s in sorted({r["season"] for r, _ in here})}
    return {"schema": "modelrecord.v1", "years": sorted({int(r["day"][:4]) for r, _ in got}), "leads": sorted({r["lead"] for r, _ in got}), "places": out}


def main(argv: list[str] | None = None) -> int:
    from bb import yrscore
    text = json.dumps(table(yrscore.frame()), indent=1, sort_keys=True) + "\n"
    if "--write" in (sys.argv[1:] if argv is None else argv):
        (config.ROOT / OUT).write_text(text)
        print(f"wrote {OUT}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
