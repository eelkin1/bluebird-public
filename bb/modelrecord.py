"""    python -m bb.modelrecord            (prints the table)
    python -m bb.modelrecord --write    (reports/scorecard/models.json; needed again only when the frame changes)
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

from bb import config, humanrecord, standings, units, yrframe

OUT = Path("reports/scorecard/models.json")
KINDS = {"temp_max": "highs", "temp_min": "lows"}


def middle(row: dict) -> dict[str, float] | None:
    """Each model's middle forecast for one day in kelvin; None unless every model has one."""
    from bb import yrscore
    if row["truth"] is None or not row["nbm"] or not row["wn3_hours"]:
        return None
    out = {src: statistics.median(vals.values()) for src, vals in row["members"].items() if vals}
    out |= {"nbm": row["nbm"]["50"], "wn3": yrscore.wn3_day(row["wn3_hours"], row["kind"])["50"]}
    return out if set(out) == {"nbm", "wn3", "gefs", "ecmwf"} else None


def _key(r: dict) -> tuple:
    return r["station"], r["issue_day"], r["lead"], r["kind"]


def mixes(frame: list[dict], live: set[str]) -> dict[tuple, dict[str, float]]:
    """{row key: {bb, without}} in kelvin: the fitted mix, each year with the other year's fit, and the same without WeatherNext."""
    from bb import yrscore as Y
    c, out = config.load("yearround"), {}
    rows = [r | {"x": x, "year": int(r["day"][:4])} for r in frame if r["truth"] is not None and r["lines"] and (x := Y.predictors(r))]
    for name in live:
        st, kind = name.split()
        here = [r for r in rows if (r["station"], r["kind"]) == (st, kind)]
        for who, use in (("bb", here), ("without", [r | {"x": r["x"] | {"w": r["x"]["n"]}} for r in here])):
            for f in yrframe.folds(c):
                fit = Y.emos_fit([r for r in use if r["year"] == f["fit"] and not r["not_independent"]], c)
                test = [r for r in use if r["year"] == f["score"]]
                for r, mu in zip(test, Y.emos_predict(fit, test, c)[0]):
                    out.setdefault(_key(r), {})[who] = float(mu)
    return out


def errors(frame: list[dict], live: dict) -> list[tuple[dict, dict[str, float]]]:
    """[(row, {who: forecast minus truth, in kelvin})]: only days every one of them forecast."""
    recs, own = humanrecord.load()
    mix, out = mixes(frame, set(live)), []
    for r in frame:
        p, hrs = middle(r), own[r["station"]].get(r["day"]) or {}
        t = {who: (hrs.get(who) or {}).get(r["kind"]) for who in ("nws", "nbm")}
        said = humanrecord.said(recs, r["station"], r["issue_day"], r["day"], r["kind"])
        if p is None or said is None or None in t.values():
            continue
        e = {m: v - r["truth"] for m, v in p.items()} | {"nbm": p["nbm"] - units.f_to_k(t["nbm"]), "nws": said - units.f_to_k(t["nws"])}
        fit = live.get(f"{r['station']} {r['kind']}")
        if fit and r["season"] in fit["seasons"]:
            if _key(r) not in mix:
                continue
            e |= {who: v - r["truth"] for who, v in mix[_key(r)].items()}
        out.append((r, e))
    return out


def _side(errs: list[float]) -> dict:
    return {"off_k": round(statistics.fmean(map(abs, errs)), 3), "lean_k": round(statistics.fmean(errs), 3), "n": len(errs)}


def cell(rows: list[tuple[dict, dict[str, float]]]) -> dict:
    """One place and season: everyone's typical miss, closest first, and the range of Bluebird's miss minus each of the others'
    over whole weeks (below zero: clearly closer). Where Bluebird uses its own mix, only the highs or lows it uses it for."""
    ours = [(r, e) for r, e in rows if "bb" in e]
    rows = ours or rows
    who = [m for m in rows[0][1] if m != "without"]
    kinds = sorted({r["kind"] for r, _ in rows})
    ranked = [{"id": m, **_side([e[m] for _, e in rows]), **{KINDS[k]: _side([e[m] for r, e in rows if r["kind"] == k]) for k in kinds}} for m in who]
    ranked.sort(key=lambda x: (x["off_k"], x["id"]))
    out = {"days": len({r["day"] for r, _ in rows}), "forecasts": len(rows), "kinds": [KINDS[k] for k in kinds], "seasons": sorted({r["season"] for r, _ in rows}), "who": ranked}
    if ours:
        gap = lambda a, b: standings.spread([(r["day"], abs(e[a]) - abs(e[b])) for r, e in ours])     # noqa: E731
        out |= {"gaps": {m: gap("bb", m) for m in who if m != "bb"}, "without": {**_side([e["without"] for _, e in ours]), "gap_nws": gap("without", "nws")}}
    return out


def table(frame: list[dict]) -> dict:
    live = json.loads((config.ROOT / "config" / "yearround_fit.json").read_text())
    got = errors(frame, live)
    out: dict[str, dict] = {}
    for st in sorted({r["station"] for r, _ in got}):
        here = [x for x in got if x[0]["station"] == st]
        out[st] = {"all": cell(here)} | {s: cell([x for x in here if x[0]["season"] == s]) for s in sorted({r["season"] for r, _ in here})}
    return {"schema": "modelrecord.v2", "years": sorted({int(r["day"][:4]) for r, _ in got}), "leads": sorted({r["lead"] for r, _ in got}), "places": out}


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
