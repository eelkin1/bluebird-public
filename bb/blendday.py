"""The Blend's daily snow chance, and a fair re-test of how a trip number starts (N2 of reports/reviews/step3-C3.md).

    python -m bb.blendday nbp              (data/blendday/nbp.csv, both winters, days 1-9)
    python -m bb.blendday ens [--part 1/2] (data/blendday/ens12*.csv, GEFS + ECMWF members, days 1-2)
    python -m bb.blendday score [--write]  (reports/blendday.md, data/blendday/score.json)
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import baseline, config, grib, officiallog, snowstart, tripreplay

OUT = Path("data/blendday")
TRIP = Path("data/tripwire")
IN_M = 0.0254
PCTS = {"S24P1": 10, "S24P2": 25, "S24P5": 50, "S24P7": 75, "S24P9": 90}
STATIONS = {"krdu": "KRDU", "kbos": "KBOS", "khya": "KHYA", "kewr": "KEWR"}
# Byte offset of each station's block: the archive's bulletins are fixed length (V4.2, V4.3); each read is checked.
OFFSETS = {"kbos": 15442166, "kewr": 17723126, "khya": 19474589, "krdu": 24127229}
CYCLE_H = 7
NBP_COLS = ["issued", "day", "date", "place", "p10", "p25", "p50", "p75", "p90", "p_1in", "p_4in"]
ENS_COLS = ["issued", "day", "date", "place", "src", "p_1in", "n"]
RULES = ("today_floor", "today_daily", "ensembles", "blend_daily")


# ----- the bulletin -------------------------------------------------------------------------------
def p_at_least(pcts: dict[int, float], x_m: float) -> float:
    """P(24-h snow >= x) from the bulletin's percentiles (metres). All tied at zero: 0."""
    if max(pcts.values()) <= 0:
        return 0.0
    f = baseline.cdf_from_percentiles(pcts, x_m)
    if f is None:                                     # every percentile the same amount
        return 1.0 if max(pcts.values()) >= x_m else 0.0
    return min(1.0, max(0.0, 1.0 - f))


def daily(block: str) -> list[dict]:
    """One station's bulletin -> [{end_utc, pcts (m), p_1in, p_4in}], one per 24-hour snow window."""
    rows = officiallog.parse_block(block)["rows"]
    if any(k not in rows for k in PCTS):
        return []
    by = {k: dict(map(tuple, rows[k])) for k in PCTS}
    out = []
    for end in sorted(by["S24P5"]):
        if any(end not in by[k] or by[k][end] < 0 for k in PCTS):
            continue
        pc = {q: by[k][end] / 10.0 * IN_M for k, q in PCTS.items()}
        out.append({"end_utc": end, "pcts": pc, "p_1in": p_at_least(pc, IN_M), "p_4in": p_at_least(pc, 4 * IN_M)})
    return out


def nbp_url(d: date) -> str:
    c = officiallog.cfg()["nbm"]
    return f"{c['bucket']}/blend.{d:%Y%m%d}/{CYCLE_H:02d}/text/{c['products']['nbp']}.t{CYCLE_H:02d}z"


def nbp_rows(issued: date, get=grib.http_get) -> list[dict]:
    out = []
    for p, sid in STATIONS.items():
        txt = get(nbp_url(issued), f"bytes={OFFSETS[p]}-{OFFSETS[p] + 5000}").decode("ascii", "replace")
        block = officiallog.blocks(txt).get(sid)
        if block is None:
            raise ValueError(f"{issued} {sid}: not at its offset")
        for w in daily(block):
            d = date.fromisoformat(w["end_utc"][:10]) - timedelta(days=1)
            out.append({"issued": issued.isoformat(), "day": (d - issued).days + 1, "date": d.isoformat(), "place": p,
                        **{f"p{q}": round(v, 5) for q, v in w["pcts"].items()},
                        "p_1in": round(w["p_1in"], 4), "p_4in": round(w["p_4in"], 4)})
    return out


def mornings() -> list[date]:
    out = []
    for w in config.load("tripwires")["replay"]["winters"]:
        a, b = tripreplay.winter_dates(w)
        out += [a + timedelta(days=i) for i in range((b - a).days + 1)]
    return out


def fetch_nbp(get=grib.http_get) -> tuple[int, list[str]]:
    def one(d):
        try:
            return nbp_rows(d, get), None
        except (OSError, ValueError) as e:
            return [], f"{d}: {type(e).__name__}: {e}"[:120]
    with ThreadPoolExecutor(8) as ex:
        got = list(ex.map(one, mornings()))
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "nbp.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=NBP_COLS)
        w.writeheader()
        w.writerows(r for rs, _ in got for r in rs)
    return sum(bool(r) for r, _ in got), [g for _, g in got if g]


# ----- the ensembles, days 1-2 --------------------------------------------------------------------
def alternate() -> list[date]:
    """Every second morning of each winter."""
    out = []
    for w in config.load("tripwires")["replay"]["winters"]:
        a, b = tripreplay.winter_dates(w)
        out += [a + timedelta(days=i) for i in range(0, (b - a).days + 1, 2)]
    return out


def ens_rows(issued: date) -> list[dict]:
    """The replay's own recipes (bb.tripgefs, bb.btecsnow), with days 1-2 in place of days 3-7."""
    from bb import btecsnow, tripgefs
    gc = tripgefs.cfg()
    keep = gc["days"], btecsnow.DAYS
    gc["days"], btecsnow.DAYS = [1, 2], range(1, 3)
    try:
        rows = [dict(r, src="gefs") for r in tripgefs.issuance_rows(issued)]
        pl = config.load("places")["places"]
        places = {p: {"lat": pl[p]["lat"], "lon": pl[p]["lon"]} for p in STATIONS}
        try:
            c, vals = btecsnow.fetch_issuance(issued, places, workers=24)
            rows += [dict(r, src="ecmwf") for r in btecsnow.rows_for(issued, c, vals, places)]
        except LookupError as e:
            print(f"{issued}: {e}", file=sys.stderr)
    finally:
        gc["days"], btecsnow.DAYS = keep
    return [{"issued": r["issued"], "day": r["day"], "date": r["date"], "place": r["place"], "src": r["src"],
             "p_1in": r["p"], "n": r["cycle"].rsplit("n=", 1)[-1]} for r in rows if r["hazard"] == "snow_lo"]


def fetch_ens(part: int, parts: int) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"ens12.part{part}.csv"
    done = {r["issued"] for r in _read(path)}
    if not path.exists():
        path.write_text(",".join(ENS_COLS) + "\n")
    for d in alternate()[part - 1::parts]:
        if d.isoformat() in done:
            continue
        rows = ens_rows(d)
        with open(path, "a", newline="") as f:
            csv.DictWriter(f, fieldnames=ENS_COLS).writerows(rows)
        print(d, len(rows), flush=True)


# ----- scoring ------------------------------------------------------------------------------------
def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path) as f:
        return list(csv.DictReader(f))


def truth() -> dict[tuple[str, str], float]:
    return {(p, t["date"]): t["snow_m"] for w in config.load("tripwires")["replay"]["winters"] for p in STATIONS
            for t in tripreplay.read_truth(p, w) if t["snow_m"] is not None}


def starts(ens: dict[str, float], floor: float | None, day: float) -> dict[str, float]:
    """The four starts for one place-day; where the floor doesn't reach, today's rule is the ensembles alone."""
    return {"today_floor": snowstart.combine(ens, floor)[0], "today_daily": snowstart.combine(ens, day)[0],
            "ensembles": snowstart.ensemble_mean(ens), "blend_daily": day}


def brier(rows: list[dict], who: str) -> float:
    return sum((r[who] - r["y"]) ** 2 for r in rows) / len(rows)


def interval(rows: list[dict], a: str, b: str, n: int = 2000) -> tuple[float, float]:
    """90% interval of Brier(a) - Brier(b), whole ISO weeks redrawn with replacement."""
    by: dict = {}
    for r in rows:
        s = by.setdefault(date.fromisoformat(r["date"]).isocalendar()[:2], [0.0, 0])
        s[0] += (r[a] - r["y"]) ** 2 - (r[b] - r["y"]) ** 2
        s[1] += 1
    ks, rng, out = list(by.values()), random.Random(1), []
    for _ in range(n):
        pick = rng.choices(ks, k=len(ks))
        out.append(sum(x[0] for x in pick) / sum(x[1] for x in pick))
    out.sort()
    return out[int(0.05 * n)], out[int(0.95 * n)]


def winter(d: str) -> str:
    y, m = int(d[:4]), int(d[5:7])
    y0 = y if m >= 7 else y - 1
    return f"{y0}-{(y0 + 1) % 100:02d}"


def floor_rows(nbp: dict, tr: dict) -> list[dict]:
    """Question 1: every morning, days 1-2, the floor beside the daily chance."""
    out = []
    for w in config.load("tripwires")["replay"]["winters"]:
        for r in _read(TRIP / f"nbm_{w}.csv"):
            k = (r["issued"], r["date"], r["place"])
            obs = tr.get((r["place"], r["date"]))
            if r["hazard"] == "snow_lo" and r["p"] and k in nbp and obs is not None:
                out.append({"issued": k[0], "date": k[1], "place": k[2], "day": int(r["day"]), "floor": float(r["p"]),
                            "daily": nbp[k], "obs_m": obs, "y": int(obs >= IN_M - 1e-9)})
    return out


def start_rows(ens: dict, floors: dict, nbp: dict, tr: dict) -> list[dict]:
    out = []
    for k, v in sorted(ens.items()):
        obs = tr.get((k[2], k[1]))
        if len(v) < 2 or k not in nbp or obs is None:
            continue
        out.append({"issued": k[0], "date": k[1], "place": k[2], "obs_m": obs, "y": int(obs >= IN_M - 1e-9),
                    **starts(v, floors.get(k), nbp[k])})
    return out


def table(rows: list[dict], whos) -> dict:
    out = {"n": len(rows), "snow_days": sum(r["y"] for r in rows), "all": {}, "by_winter": {}}
    for w in whos:
        out["all"][w] = {"brier": round(brier(rows, w), 4), "mean_p": round(sum(r[w] for r in rows) / len(rows), 4)}
    for wn in sorted({winter(r["date"]) for r in rows}):
        rs = [r for r in rows if winter(r["date"]) == wn]
        out["by_winter"][wn] = {"n": len(rs), "snow_days": sum(r["y"] for r in rs)} | {w: round(brier(rs, w), 4)
                                                                                     for w in whos}
    return out


def score() -> dict:
    tr = truth()
    nbp = {(r["issued"], r["date"], r["place"]): float(r["p_1in"]) for r in _read(OUT / "nbp.csv")}
    q1 = floor_rows(nbp, tr)
    floors = {(r["issued"], r["date"], r["place"]): r["floor"] for r in q1}
    e12: dict = {}
    for f in sorted(OUT.glob("ens12*.csv")):
        for r in _read(f):
            e12.setdefault((r["issued"], r["date"], r["place"]), {})[r["src"]] = float(r["p_1in"])
    e37: dict = {}
    for w in config.load("tripwires")["replay"]["winters"]:
        for src in ("gefs", "ecmwf"):
            for r in _read(TRIP / f"{src}_{w}.csv"):
                if r["hazard"] == "snow_lo" and r["p"]:
                    e37.setdefault((r["issued"], r["date"], r["place"]), {})[src] = float(r["p"])
    out = {"floor_vs_daily": table(q1, ("floor", "daily"))}
    out["floor_vs_daily"]["daily_minus_floor_90"] = [round(x, 4) for x in interval(q1, "daily", "floor")]
    for name, e in (("days_1_2", e12), ("days_3_7", e37)):
        rows = start_rows(e, floors, nbp, tr)
        if not rows:
            continue
        t = table(rows, RULES)
        t["minus_today_90"] = {w: [round(x, 4) for x in interval(rows, w, "today_floor")] for w in RULES[1:]}
        out[name] = t
    return out


def verdict(t: dict, who: str, base: str, ci: list[float] | None = None) -> bool:
    """Lower Brier in every winter, and (when given) an interval wholly below zero."""
    return all(w[who] < w[base] for w in t["by_winter"].values()) and (ci is None or ci[1] < 0)


NAMES = {"floor": "Largest 6-hour chance (live)", "daily": "Bulletin's whole-day chance",
         "today_floor": "Today's rule (live)", "today_daily": "Today's rule with the bulletin",
         "ensembles": "Ensembles alone", "blend_daily": "Bulletin alone"}


def report(s: dict) -> str:
    """reports/blendday.md from the scores; every figure comes from `s`."""
    out = ["# The Blend's daily snow number, and how a trip number starts", "",
           "Written by `python -m bb.blendday score --write` (rules fixed beforehand, in the module's docstring). "
           "Score: Brier, lower is better, for 1 inch of snow in a day at the four replay places.", ""]
    for key, title, base in (("floor_vs_daily", "Which Blend number (days 1-2)", "floor"),
                             ("days_1_2", "How a trip number starts, days 1-2", "today_floor"),
                             ("days_3_7", "How a trip number starts, days 3-7", "today_floor")):
        t = s.get(key)
        if not t:
            continue
        wins = list(t["by_winter"])
        out += [f"## {title}", "", f"{t['n']} place-days, {t['snow_days']} with an inch or more.", "",
                "| Number | All | " + " | ".join(wins) + " | Mean chance | Difference from live, 90% interval |",
                "|---|---|" + "---|" * len(wins) + "---|---|"]
        for w, a in t["all"].items():
            ci = (t.get("minus_today_90") or {"daily": t.get("daily_minus_floor_90")}).get(w)
            out.append(f"| {NAMES[w]} | {a['brier']:.4f} | " + " | ".join(f"{t['by_winter'][x][w]:.4f}" for x in wins)
                       + f" | {a['mean_p']:.1%} | " + (f"{ci[0]:+.4f} to {ci[1]:+.4f}" if ci else "live") + " |")
        better = [NAMES[w] for w in t["all"] if w != base
                  and verdict(t, w, base, (t.get("minus_today_90") or {}).get(w))]
        out += ["", "Better than live by the rule: " + (", ".join(better) if better else "none") + ".", ""]
    out += ["Limits: two winters, two of the three ensembles (no Canadian archive), no inland or mountain place. The "
            "bulletin's day runs 7 am to 7 am ET against a midnight-to-midnight truth, which counts against it.", ""]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bb.blendday")
    ap.add_argument("cmd", choices=("nbp", "ens", "score"))
    ap.add_argument("--part", default="1/1")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "nbp":
        n, gaps = fetch_nbp()
        print(f"{n} mornings; {len(gaps)} gaps", *gaps[:8], sep="\n")
    elif a.cmd == "ens":
        fetch_ens(*(int(x) for x in a.part.split("/")))
    else:
        s = score()
        if a.write:
            (OUT / "score.json").write_text(json.dumps(s, indent=1) + "\n")
            Path("reports/blendday.md").write_text(report(s))
        print(json.dumps(s, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
