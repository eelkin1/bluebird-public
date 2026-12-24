"""A **spell** (one region, one three-day block) is the unit of evidence. Comparisons use shared questions only. A
forecaster's own scores stay out of the output until it has `show_from_spells`; until then only its counts are given.
The only way to be called better or worse at anything is a **claim** (ledger/skill/claims.jsonl): an early sign written down
on the month's first look, then one test on spells that begin later, whose result is written down and never revised.

    python -m bb.standings run [--root .] [--no-claims]     (reports/scorecard/standings.json)
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, records

UTC = timezone.utc
CLAIMS = "ledger/skill/claims.jsonl"
OUT = "reports/scorecard/standings.json"
SEATS = ("analyst", "after")                 # forecasters; everyone else is code, a model or an official forecast
APART = {"ice", "grace"}                      # nothing measures ice; K-ville is never pooled


def _day(r: dict, field: str) -> str:
    return records._t(r[field]).astimezone(ZoneInfo(records.cfg()["tz"])).date().isoformat()


def key(r: dict) -> tuple:
    """The same question asked on the same day, whoever answers and in whichever case."""
    return (r["place"], r["start_utc"], r["end_utc"] or r["question"], r["weather"], r["op"], None if r["line"] is None else round(float(r["line"]), 5), _day(r, "made_utc"))


def fair(rows: list[dict]) -> list[dict]:
    """The rows a comparison may use: a scored chance, not three hours into its own window, first round, newest that day."""
    best: dict[tuple, dict] = {}
    for r in rows:
        if r["status"] != "scored" or r["p"] is None or r["lead"] == "open" or r["weather"] in APART or r["round"] == 2:
            continue
        k = (r["who"], *key(r))
        if k not in best or r["made_utc"] >= best[k]["made_utc"]:
            best[k] = r
    return list(best.values())


def miss(r: dict) -> float:
    return (r["p"] - r["happened"]) ** 2


def mean(xs) -> float | None:
    xs = list(xs)
    return round(sum(xs) / len(xs), 4) if xs else None


@functools.lru_cache(maxsize=None)
def t_value(level: float, df: int) -> float:
    """Student's two-sided t: how many standard errors hold `level` of the time with `df` degrees of freedom."""
    import numpy as np
    x = np.linspace(0, 400, 800_001)
    y = np.exp(math.lgamma((df + 1) / 2) - math.lgamma(df / 2)) / math.sqrt(df * math.pi) * (1 + x * x / df) ** (-(df + 1) / 2)
    area = np.concatenate([[0], np.cumsum((y[1:] + y[:-1]) / 2)]) * (x[1] - x[0])
    return float(np.interp(level / 2, area, x))


def spread(rows: list[tuple[str, float]]) -> list[float] | None:
    """The range of the mean of (date, value): whole weeks are what varies, and few weeks make it wide. None under four."""
    from bb import dayscore
    c = records.cfg()["range"]
    by: dict[str, list[float]] = defaultdict(list)
    for d, v in rows:
        by[dayscore.week(d)].append(v)
    k, n = len(by), len(rows)
    if k < c["weeks_min"]:
        return None
    m = sum(v for _, v in rows) / n
    se = math.sqrt(k / (k - 1) * sum((sum(v) - len(v) * m) ** 2 for v in by.values())) / n
    q = t_value(float(c["level"]), k - 1) * se
    return [round(m - q, 4), round(m + q, 4)]


def compare(diffs: list[tuple[dict, float]]) -> dict:
    """[(row, difference)] -> mean, counts and the range. Below zero: better."""
    return {"diff": mean(d for _, d in diffs), "n": len(diffs), "spells": len({r["spell"] for r, _ in diffs}),
            "margin": spread([(_day(r, "start_utc"), d) for r, d in diffs])}


def against(rows: list[dict]) -> dict[str, list[tuple[dict, float]]]:
    """{forecaster: [(row, its miss minus its colleagues' average miss)]}: at least two colleagues on the same question; the
    Red Team and the Wildcard against the draft they read."""
    by: dict[tuple, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        by[key(r)][r["who"]] = r
    out: dict[str, list] = defaultdict(list)
    for got in by.values():
        analysts = {w: r for w, r in got.items() if r["group"] == "analyst"}
        for w, r in got.items():
            if r["group"] == "analyst":
                rest = [miss(o) for v, o in analysts.items() if v != w]
                if len(rest) >= 2:
                    out[w].append((r, miss(r) - sum(rest) / len(rest)))
            elif r["group"] == "after" and "draft" in got:
                out[w].append((r, miss(r) - miss(got["draft"])))
    return out


def beside(rows: list[dict], a: str, b: str) -> list[tuple[dict, float]]:
    """[(a's row, a's miss minus b's)] on the questions both answered, leaving out what can't be set beside the Blend."""
    skip = set(records.cfg()["not_against_blend"]) if "blend" in (a, b) else set()
    mine, theirs = ({key(r): r for r in rows if r["who"] == w and r["weather"] not in skip} for w in (a, b))
    return [(mine[k], miss(mine[k]) - miss(theirs[k])) for k in mine if k in theirs]


def contests(rows: list[dict]) -> dict[tuple[str, str], list]:
    """{(who, rival): [(row, difference)]}: each forecaster against the others and against each outside number; the team,
    the models and code against the Blend."""
    c = records.cfg()
    out = {(w, "others"): d for w, d in against(rows).items()}
    for w in sorted({r["who"] for r in rows}):
        seat = c["who"][w]["group"] in SEATS if w in c["who"] else False
        for b in c["rivals"] if seat else ["blend"]:
            if w != b and (d := beside(rows, w, b)):
                out[(w, b)] = d
    return out


def cuts(r: dict) -> list[tuple[str, str]]:
    """The cuts one row belongs to: everything, place, weather, lead, and place by weather. Nothing finer."""
    out = [("all", "all"), ("lead", r["lead"]), ("weather", r["weather"])]
    if r["area"] != "unsorted":
        out += [("area", r["area"]), ("area x weather", f"{r['area']} x {r['weather']}")]
    return out


# ----- claims --------------------------------------------------------------------------------------
def read_claims(root: Path) -> list[dict]:
    """The file's lines. A line that can't be read stops the run rather than losing a result."""
    path = root / CLAIMS
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()] if path.is_file() else []


def cell(c: dict) -> tuple:
    return (c["who"], c["rival"], c["cut"], c["value"])


def claims_of(lines: list[dict]) -> list[dict]:
    """Each early sign with its one result: the first written counts."""
    done: dict[tuple, dict] = {}
    for x in lines:
        if x["kind"] == "result":
            done.setdefault((*cell(x), x["since"]), x)
    out = []
    for x in lines:
        if x["kind"] == "sign":
            r = done.get((*cell(x), x["since"]))
            out.append({**x, **({k: r[k] for k in ("state", "tested", "only_here")} if r else {"state": "early sign"})})
    return out


def screen(fights: dict[tuple[str, str], list], old: list[dict], today: str) -> list[dict]:
    """New early signs. Against the outside numbers only the overall record is tried. A cut already on file stays out while
    it is open or held up, and for `rest_days` after a failure. No sizes are saved: they would be scores, seen early."""
    c, new, busy = records.cfg()["claim"], [], set()
    for x in claims_of(old):
        if x["state"] != "did not hold up" or (date.fromisoformat(today) - date.fromisoformat(x["tested"])).days < c["rest_days"]:
            busy.add(cell(x))
    for (w, rival), ds in sorted(fights.items()):
        cells: dict[tuple, list] = defaultdict(list)
        for r, d in ds:
            for cut in cuts(r) if rival == "others" else [("all", "all")]:
                cells[cut].append((r, d))
        for (cut, value), got in sorted(cells.items()):
            if (w, rival, cut, value) in busy or len({r["spell"] for r, _ in got}) < c["spells"]:
                continue
            m = compare(got)["margin"]
            if m and not m[0] <= 0 <= m[1]:
                new.append({"kind": "sign", "who": w, "rival": rival, "cut": cut, "value": value, "since": today, "better": m[1] < 0,
                            "weather": sorted({r["weather"] for r, _ in got})})
    return new


def _later(claim: dict, fights: dict) -> list[tuple[dict, float]]:
    return [(r, d) for r, d in fights.get((claim["who"], claim["rival"]), []) if r["spell"].split(":")[-1] > claim["since"]]


def _in(claim: dict, ds: list) -> list:
    return [(r, d) for r, d in ds if (claim["cut"], claim["value"]) in cuts(r)]


def test(claim: dict, fights: dict, today: str) -> dict | None:
    """The one test, on the day `later_spells` later spells are in; None before that. `only_here`: is its lead in this cut
    clearly larger than its lead everywhere else in the same weeks (None when that can't be told)?"""
    later = _later(claim, fights)
    got = _in(claim, later)
    if len({r["spell"] for r, _ in got}) < records.cfg()["claim"]["later_spells"]:
        return None
    m = compare(got)["margin"]
    held = bool(m) and (m[1] < 0 if claim["better"] else m[0] > 0)
    only = None
    if held and claim["cut"] != "all":
        ids = {id(r) for r, _ in got}
        rest = mean(d for r, d in later if id(r) not in ids)
        if rest is not None:
            gap = spread([(_day(r, "start_utc"), d - rest) for r, d in got])
            only = bool(gap) and (gap[1] < 0 if claim["better"] else gap[0] > 0)
    return {"kind": "result", **{k: claim[k] for k in ("who", "rival", "cut", "value", "since")}, "tested": today,
            "state": "held up" if held else "did not hold up", "only_here": only}


def step(fights: dict, old: list[dict], today: str) -> list[dict]:
    """The lines a run adds: results that have come due, and once a month a look for new early signs."""
    new = [r for x in claims_of(old) if x["state"] == "early sign" and (r := test(x, fights, today))]
    if not any(x["kind"] == "look" and x["on"][:7] == today[:7] for x in old):
        new += [{"kind": "look", "on": today}, *screen(fights, old + new, today)]
    return new


# ----- the answer ----------------------------------------------------------------------------------
def ready_by(spells: int, today: date, after: bool = False) -> str | None:
    """About when a forecaster reaches the line: a spell a region a block. The Red Team and the Wildcard answer only the
    briefing's own questions, so one region."""
    c = records.cfg()
    pts = (config.load("skillq").get("fixed") or {}).get("places") or []
    regions = {"one"} if after else {records.area(p["lat"], p["lon"])[1] for p in pts} - {"unsorted"}
    left = c["show_from_spells"] - spells
    return (today + timedelta(days=math.ceil(left / len(regions) * c["spell_days"]))).isoformat() if regions and left > 0 else None


def changes(mine: list[dict], field: str) -> list[dict]:
    """[{"from": day, "to": value}]: each day a forecaster's model or instructions changed, the first use included."""
    out: list[dict] = []
    for r in sorted((r for r in mine if r[field]), key=lambda r: r["made_utc"]):
        if not out or out[-1]["to"] != r[field]:
            out.append({"from": _day(r, "made_utc"), "to": r[field]})
    return out


def forecaster(w: str, rows: list[dict], fairs: list[dict], fights: dict, claims: list[dict], today: date) -> dict:
    c = records.cfg()
    mine, use = [r for r in rows if r["who"] == w], [r for r in fairs if r["who"] == w]
    n = len({r["spell"] for r in use})
    out = {"who": w, "name": c["who"][w]["name"], "group": c["who"][w]["group"], "answered": len(mine), "waiting": sum(r["status"] == "waiting" for r in mine),
           "scored": len(use), "spells": n, "needs": c["show_from_spells"], "shown": n >= c["show_from_spells"],
           "models": changes(mine, "model"), "instructions": changes(mine, "instructions"), "ready_by": ready_by(n, today, c["who"][w]["group"] == "after")}
    # what has been answered, by cut: counts only. A verdict on a cut comes from a claim that held up, never from here
    cells: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    to_come: dict[str, Counter] = defaultdict(Counter)
    for r in use:
        for cut, v in cuts(r):
            cells[cut][v].add(r["spell"])
    for r in mine:
        if r["status"] == "waiting" and r["round"] != 2 and r["weather"] not in APART and r["lead"] != "open":
            for cut, v in cuts(r):
                to_come[cut][v] += 1
    out["evidence"] = {cut: {v: len(s) for v, s in sorted(vs.items())} for cut, vs in cells.items()}
    out["to_come"] = {cut: dict(sorted(n.items())) for cut, n in to_come.items()}
    if out["shown"]:
        out |= {"miss": mean(miss(r) for r in use), "against": {b: compare(d) for (v, b), d in fights.items() if v == w},
                "weather": {b: sorted({r["weather"] for r, _ in d}) for (v, b), d in fights.items() if v == w},
                "echo": {k: mean(abs(r["p"] - float(r[f])) for r in use if r[f] is not None) for k, f in (("nws", "shown_nws"), ("blend", "shown_blend"))},
                "claims": [x for x in claims if x["who"] == w]}
    return out


def sources(rows: list[dict], fairs: list[dict], claims: list[dict]) -> list[dict]:
    """Code, the models, the team and the official forecasts: how much is on record, their scores from the same 50 spells, and
    what held up against the Blend."""
    c, out = records.cfg(), []
    for w, info in c["who"].items():
        if info["group"] in SEATS:
            continue
        use = [r for r in fairs if r["who"] == w]
        amounts = [r for r in rows if r["who"] == w and r["value"] is not None and r["status"] == "scored" and r["weather"] in ("high", "low")]
        if use or amounts:
            n = len({r["spell"] for r in use + amounts})
            shown = n >= c["show_from_spells"]
            out.append({"who": w, "name": info["name"], "group": info["group"], "chances": len(use), "amounts": len(amounts), "spells": n, "shown": shown,
                        **({"miss": mean(miss(r) for r in use) if use else None, "claims": [x for x in claims if x["who"] == w]} if shown else {})})
    return out


def standings(root: Path, now: datetime, save_claims: bool = True) -> dict:
    from bb import roles
    c = records.cfg()
    rows = records.build(root)
    fairs = fair(rows)
    fights = contests(fairs)
    today = now.astimezone(ZoneInfo(c["tz"])).date()
    old = read_claims(root)
    new = step(fights, old, today.isoformat())
    if new and save_claims:
        (root / CLAIMS).parent.mkdir(parents=True, exist_ok=True)
        with open(root / CLAIMS, "a") as f:
            f.writelines(json.dumps(x, sort_keys=True) + "\n" for x in new)
    claims = claims_of(old + new)
    names = [w for w, i in c["who"].items() if i["group"] in SEATS]
    points: dict[str, set] = defaultdict(set)
    for r in rows:
        if r["who"] in names and r["point"]:
            points[r["area"]].add(r["point"])
    return {"schema": "standings.v2", "made_utc": records._utc(now), "record": {k: v for k, v in records.counts(rows).items() if k in ("rows", "status", "unsorted")},
            "first_day": min((_day(r, "start_utc") for r in rows), default=None), "spells": len({r["spell"] for r in fairs}),
            "points": {a: sorted(p) for a, p in sorted(points.items())},
            "forecasters": [forecaster(w, rows, fairs, fights, claims, today) for w in names],
            "sources": sources(rows, fairs, claims), "roles": roles.report(root, rows)}


def main(argv=None) -> int:
    from bb.output import atomic_write
    ap = argparse.ArgumentParser(prog="python -m bb.standings")
    ap.add_argument("cmd", choices=["run"])
    ap.add_argument("--root", default=str(config.ROOT))
    ap.add_argument("--no-claims", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.root)
    records.write(records.build(root), root)
    s = standings(root, datetime.now(UTC), not a.no_claims)
    path = root / OUT
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, (json.dumps(s, indent=1) + "\n").encode())
    print(json.dumps({"ok": True, "rows": s["record"]["rows"], "spells": s["spells"], "unsorted": s["record"]["unsorted"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
