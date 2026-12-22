"""Trip-wire replay part 4: score the screen against what happened, tune to the budgets (level 2.6).

Inputs (all committed): `data/tripwire/truth_*`, `spc_*`, `nbm_<winter>.csv` (days 1-10, every
morning), `gefs_<winter>.csv` (snow days 3-7, Mondays). Definitions (JC-38):

- A wire is (place, group, target date). Groups: snow (1 in Durham, 4 in elsewhere), ice (Durham,
  0.01 in), ice_hi (all places, FRAM 0.10 in), wind, cold, rain, severe (SPC), jump (any hazard's
  odds for the same date moving 25 points between consecutive NBM mornings).
- Each morning the screen takes the largest odds any source gives for the wire. A wire trips when
  they reach the group's trip_p. A **trip** is a new case: consecutive tripped target dates for the
  same place and group count once (a two-day storm is one case, however many mornings show it).
- **Catch:** a day that met plan thresholds counts as caught when its wire tripped on some morning
  on or before the day. Ice and ice_hi share one truth (freezing rain or drizzle observed), so an
  ice day is caught by either wire. Rates use only days the screen covers.
- **Heads-up:** odds ≥ p_base for the same wire on two mornings running (severe excluded: no
  probability). Consecutive dates merge, like trips.

    python -m bb.tripscore [--write]

Prints the report; `--write` writes `reports/tripwire_replay.md` and `data/tripwire/score.json`.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import date, timedelta

from bb import config, tripreplay, tripwires

GRID = [0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50]
PROB_GROUPS = ["snow", "snow_major", "ice", "ice_hi", "wind", "cold", "rain"]
NBM_HZ = {"gust": "wind", "cold": "cold", "rain": "rain", "ice_hi": "ice_hi"}
TRUTH_OF = {"snow": "snow", "snow_major": "snow_major", "ice": "ice", "ice_hi": "ice", "wind": "wind", "cold": "cold",
            "rain": "rain", "severe": "severe"}
SPC_SLIGHT = {"SLGT", "ENH", "MDT", "HIGH"}


def cfg() -> dict:
    return config.load("tripwires")


def group_of(place: str, hazard: str) -> str | None:
    """Which wire a forecast row feeds"""
    if hazard == "snow_lo":
        return "snow"
    if hazard == "snow_hi":
        return "snow_major"
    if hazard == "ice":
        return "ice" if place == "krdu" else None
    return NBM_HZ.get(hazard)


def load_forecasts(winters: list[str]) -> dict:
    """{(issued, place, group, date): max p} over NBM and GEFS, plus the NBM-only series used by
    the jump wire: {(place, hazard, date): {issued: p}}."""
    odds: dict[tuple, float] = {}
    series: dict[tuple, dict[str, float]] = defaultdict(dict)
    d = tripreplay.out_dir()
    for w in winters:
        for src in ("nbm", "gefs"):
            p = d / f"{src}_{w}.csv"
            if not p.exists():
                continue
            with open(p) as f:
                for r in csv.DictReader(f):
                    if r["hazard"] == "gap" or r["p"] == "":
                        continue
                    g = group_of(r["place"], r["hazard"])
                    if g is None:
                        continue
                    k = (r["issued"], r["place"], g, r["date"])
                    odds[k] = max(odds.get(k, 0.0), float(r["p"]))
                    if src == "nbm":
                        series[(r["place"], g, r["date"])][r["issued"]] = float(r["p"])
    return {"odds": odds, "series": series}


def load_spc(places: list[str], winters: list[str]) -> set[tuple]:
    """(issued, place, 'severe', date) keys where SPC's outlook trips the wire: slight or higher
    on days 1-3, any area (15%+) on days 4-8."""
    spans = [tripreplay.winter_dates(w) for w in winters]
    out = set()
    for pl in places:
        p = tripreplay.out_dir() / f"spc_{pl}.csv"
        if not p.exists():
            continue
        with open(p) as f:
            for r in csv.DictReader(f):
                day, valid = int(r["day"]), date.fromisoformat(r["valid"])
                if (day <= 3 and r["threshold"] in SPC_SLIGHT) or day >= 4:
                    issued = valid - timedelta(days=day - 1)
                    if any(a <= issued <= b for a, b in spans):
                        out.add((issued.isoformat(), pl, "severe", valid.isoformat()))
    return out


def load_truth(places: list[str], winters: list[str]) -> dict[tuple, bool | None]:
    out = {}
    for pl in places:
        for w in winters:
            for row in tripreplay.read_truth(pl, w):
                for hz, v in tripreplay.events(row, pl).items():
                    out[(pl, hz, row["date"])] = v
    return out


def cases(dates_by_wire: dict[tuple, set[str]]) -> list[tuple]:
    """Merge consecutive target dates per (place, group) into cases: [(place, group, first, last)]."""
    out = []
    for (pl, g), ds in sorted(dates_by_wire.items()):
        run = []
        for d in sorted(ds):
            if run and date.fromisoformat(d) - date.fromisoformat(run[-1]) > timedelta(days=1):
                out.append((pl, g, run[0], run[-1]))
                run = []
            run.append(d)
        if run:
            out.append((pl, g, run[0], run[-1]))
    return out


def tripped(odds: dict, spc: set, thresholds: dict[str, float]) -> dict[tuple, str]:
    """{(place, group, date): first issued that tripped}."""
    first: dict[tuple, str] = {}
    for (iss, pl, g, d), p in odds.items():
        t = tripwires.line(thresholds, pl, g)
        if t is not None and p >= t - 1e-9 and iss <= d:
            k = (pl, g, d)
            first[k] = min(first.get(k, iss), iss)
    for iss, pl, g, d in spc:
        if iss <= d:
            k = (pl, g, d)
            first[k] = min(first.get(k, iss), iss)
    return first


def jumps(series: dict, points: float) -> dict[tuple, str]:
    """{(place, 'jump', date): first issued} where odds moved >= points between consecutive mornings."""
    first: dict[tuple, str] = {}
    for (pl, g, d), by in series.items():
        days = sorted(by)
        for a, b in zip(days, days[1:]):
            if date.fromisoformat(b) - date.fromisoformat(a) == timedelta(days=1) \
                    and abs(by[b] - by[a]) >= points / 100.0 - 1e-9 and b <= d:
                k = (pl, "jump", d)
                first[k] = min(first.get(k, b), b)
    return first


def covered(odds: dict, spc: set) -> set[tuple]:
    """(place, group, date) the screen had any forecast for, on or before the day."""
    out = {(pl, g, d) for (iss, pl, g, d) in odds if iss <= d}
    return out


def catch(first: dict, truth: dict, cover: set, group: str, places: list[str]) -> tuple[int, int]:
    """(caught, events) for a group, over covered event days. Ice and ice_hi pool their wires."""
    wires = ("ice", "ice_hi") if group in ("ice", "ice_hi") else (group,)
    hz = TRUTH_OF[group]
    n = c = 0
    for (pl, h, d), v in truth.items():
        if h != hz or not v or pl not in places:
            continue
        if group == "ice" and pl != "krdu":
            continue
        if group != "severe" and not any((pl, w, d) in cover for w in wires):
            continue
        n += 1
        c += any((pl, w, d) in first for w in wires)
    return c, n


def headups(odds: dict, p_base: float) -> dict[tuple, str]:
    """{(place, group, date): issued of the second morning} for odds >= p_base two mornings running."""
    hi = defaultdict(set)
    for (iss, pl, g, d), p in odds.items():
        if p >= p_base - 1e-9 and iss <= d:
            hi[(pl, g, d)].add(iss)
    out = {}
    for k, issd in hi.items():
        for i in sorted(issd):
            prev = (date.fromisoformat(i) - timedelta(days=1)).isoformat()
            if prev in issd:
                out[k] = i
                break
    return out


def weeks(winters: list[str]) -> float:
    return sum((b - a).days + 1 for a, b in (tripreplay.winter_dates(w) for w in winters)) / 7.0


def by_wire(first: dict) -> dict[tuple, set[str]]:
    out = defaultdict(set)
    for pl, g, d in first:
        out[(pl, g)].add(d)
    return out


def _only(d: dict, places: list[str]) -> dict:
    return {k: v for k, v in d.items() if k[0] in places}


def evaluate(data: dict, spc: set, truth: dict, thresholds: dict, p_base: float, jump_pts: float,
             places: list[str], winters: list[str]) -> dict:
    first = _only(tripped(data["odds"], spc, thresholds), places)
    jf = {k: v for k, v in _only(jumps(data["series"], jump_pts), places).items()
          if not any((k[0], g, k[2]) in first for g in PROB_GROUPS)}
    allc = cases(by_wire({**first, **jf}))
    storms = cases(by_wire({(k[0], "any", k[2]): v for k, v in {**first, **jf}.items()}))
    wk = weeks(winters)
    cover = covered(data["odds"], spc)
    per = {}
    for g in PROB_GROUPS + ["severe"]:
        per[g] = {"cases": sum(1 for x in allc if x[1] == g),
                  "wire_days": sum(1 for k in first if k[1] == g)}
        if g != "ice_hi":                # 0.10 in of ice has no truth here (JC-38)
            per[g]["caught"], per[g]["events"] = catch(first, truth, cover, g, places)
    per["jump"] = {"cases": sum(1 for x in allc if x[1] == "jump")}
    hu = _only(headups(data["odds"], p_base), places)
    huc = cases(by_wire(hu))
    hu_hit = sum(1 for pl, g, a, b in huc if any(
        truth.get((pl, TRUTH_OF[g], (date.fromisoformat(a) + timedelta(days=i)).isoformat()))
        for i in range((date.fromisoformat(b) - date.fromisoformat(a)).days + 1)))
    ev_tot = sum(per[g]["events"] for g in per if "events" in per[g])
    cau_tot = sum(per[g]["caught"] for g in per if "caught" in per[g])
    hus = cases(by_wire({(k[0], "any", k[2]): v for k, v in hu.items()}))
    return {"weeks": round(wk, 1), "trips": len(allc), "trips_per_week": round(len(allc) / wk, 2),
            "cards": len(storms), "cards_per_week": round(len(storms) / wk, 2),
            "headup_cards": len(hus), "headup_cards_per_week": round(len(hus) / wk, 2),
            "headups": len(huc), "headups_per_week": round(len(huc) / wk, 2), "headups_with_event": hu_hit,
            "caught": cau_tot, "events": ev_tot, "catch": round(cau_tot / ev_tot, 3) if ev_tot else None,
            "groups": per}


def sweep(data: dict, spc: set, truth: dict, base: dict, places: list[str], winters: list[str]) -> dict:
    """Each group's cases and catch across GRID, the other groups held at base."""
    out = {}
    cover = covered(data["odds"], spc)
    wk = weeks(winters)
    for g in PROB_GROUPS:
        rows = []
        for t in GRID:
            first = _only(tripped(data["odds"], set(), {g: t}), places)
            c, n = catch(first, truth, cover, g, places) if g != "ice_hi" else (0, 0)
            cs = sum(1 for x in cases(by_wire(first)) if x[1] == g)
            rows.append({"trip_p": t, "cases": cs, "wire_days": len(first), "per_week": round(cs / wk, 2),
                         "caught": c, "events": n})
        out[g] = rows
    return out


def tune(sw: dict, base: dict, target: float) -> dict[str, dict]:
    """Per group (pooled over the places): the highest trip_p on the grid that still catches
    `target` of the event days. If no grid value does, or the group has no measurable events,
    the default stays and the group is flagged (JC-38)."""
    out = {}
    for g, rows in sw.items():
        ok = [r for r in rows if r["events"] and r["caught"] / r["events"] >= target - 1e-9]
        if ok:
            out[g] = {"trip_p": max(r["trip_p"] for r in ok), "default": base[g], "meets_catch": True}
        else:
            out[g] = {"trip_p": base[g], "default": base[g], "meets_catch": False}
    return out


def run() -> dict:
    c = cfg()
    places, winters = c["replay"]["places"], list(c["replay"]["winters"])
    homes = c["replay"]["home_bases"]
    data = load_forecasts(winters)
    spc = load_spc(places, winters)
    truth = load_truth(places, winters)
    hz = c["hazards"]
    base = tripwires.lines(hz, overrides=False)
    chosen = tripwires.lines(hz)
    jump_pts = hz["model_jump"]["points"]
    p_base = c["heads_up"]["p_base"]
    b = c["replay"]["budgets"]
    sw = sweep(data, spc, truth, base, places, winters)
    tuned = tune(sw, base, b["catch_rate"])
    tp = {g: v["trip_p"] for g, v in tuned.items()}
    res = {"budgets": b, "home_bases": homes, "weeks": round(weeks(winters), 1),
           "sweep": sw, "tuned": tuned, "sweep_by_place": {pl: sweep(data, spc, truth, base, [pl], winters) for pl in places}}
    res["chosen_lines"] = {(k if isinstance(k, str) else f"{k[0]}:{k[1]}"): v for k, v in chosen.items()}
    for name, th in (("defaults", base), ("at_tuned", tp), ("chosen", chosen)):
        res[name] = {"pooled": evaluate(data, spc, truth, th, p_base, jump_pts, places, winters),
                     "by_place": {pl: evaluate(data, spc, truth, th, p_base, jump_pts, [pl], winters) for pl in places}}
    res["headup_sweep"] = {pl: [{"p_base": pb, **{k: v for k, v in evaluate(data, spc, truth, chosen, pb, jump_pts, [pl], winters).items()
                                                  if k.startswith("headup")}} for pb in (0.3, 0.4, 0.5)] for pl in homes}
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.tripscore", description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    res = run()
    for name in ("defaults", "chosen"):
        for pl, r in res[name]["by_place"].items():
            print(name, pl, {k: r[k] for k in ("cards_per_week", "trips_per_week", "headup_cards_per_week", "caught", "events", "catch")})
    print("tuned", {g: v["trip_p"] for g, v in res["tuned"].items()})
    if a.write:
        (tripreplay.out_dir() / "score.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
