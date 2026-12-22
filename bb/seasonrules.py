"""Product Document section 23 "Season rules", K-ville history addendum section 7, overfitting addendum H4 and
rule 7, ladder-lessons addendum (JC-104's in-season check), equal-weight replan (the general desk's live
checks). Reads what bb.scoring scores; decides nothing by itself.

- **Comparisons** (config/season_rules.yaml): challenger against incumbent on the same events and
  checkpoint; Brier difference (challenger minus incumbent) with a 90% block-bootstrap range over nights
  (K-ville) or cases (the desk). "worse": the range lies wholly above zero. "better": wholly below zero AND
  the live-holdout weeks agree (difference below zero on at least `min_nights // 2` holdout nights);
  "better on the season, holdout too thin" otherwise. Fewer than `min_nights`: "too few to judge".
- **Smoke alarm** (before `verdict_after`): only the harm comparisons flag, and only from
  `smoke_alarm_nights` scored nights; everything else is reported as it stands.
- **Live holdout** (overfitting rule 7): every fourth week from the anchor Monday.
- **Calibration** of every issuer with `calibration_min_cases`: mean p against the observed share's 90%
  Wilson range; rain events reported on their own.
- **JC-104**: S18 against S12 at the 21:34 ladder refresh, from ops/runs/ladder/<night>/ld-<yyyymmdd>-2134.json.
- **Behaviour**: share of tenting nights so far with a grace tap.

    python -m bb.seasonrules [--as-of YYYY-MM-DD] [--write]   (reports/season/rules-<date>.json)
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from bb import baserate, config, ledger, scoring

OUT = Path("reports/season")


def cfg() -> dict:
    return config.load("season_rules")


# ----- the live holdout (overfitting rule 7) ---------------------------------------------------
def week_index(d: date, c: dict | None = None) -> int:
    c = c or cfg()
    return (d - date.fromisoformat(str(c["holdout"]["anchor_monday"]))).days // 7


def is_holdout(d: date, c: dict | None = None) -> bool:
    c = c or cfg()
    h = c["holdout"]
    i = week_index(d, c)
    return i >= 0 and i % int(h["every"]) == int(h["offset"])


# ----- comparisons ------------------------------------------------------------------------------
def paired(binary: list[dict], chal: str, inc: str, family: str, checkpoint: str) -> list[dict]:
    """Rows scored for both issuers on the same event and checkpoint: {block, date, pc, pi, y}."""
    by: dict[tuple, dict] = {}
    for r in binary:
        if r["family"] == family and r["checkpoint"] == checkpoint and r["issuer"] in (chal, inc):
            by.setdefault((r["sig"], r["checkpoint"]), {})[r["issuer"]] = r
    out = []
    for (_sig, _cp), d in sorted(by.items()):
        if chal in d and inc in d:
            r = d[inc]
            out.append({"block": r["block"], "date": r.get("date") or r["block"][-10:],
                        "pc": d[chal]["p"], "pi": r["p"], "y": r["y"]})
    return out


def diff_range(rows: list[dict], boot: dict) -> tuple[float, list[float] | None]:
    """Brier(challenger) - Brier(incumbent) and its 90% range, resampling blocks."""
    d = float(np.mean([(r["pc"] - r["y"]) ** 2 - (r["pi"] - r["y"]) ** 2 for r in rows]))
    by: dict[str, list[float]] = {}
    for r in rows:
        by.setdefault(r["block"], []).append((r["pc"] - r["y"]) ** 2 - (r["pi"] - r["y"]) ** 2)
    keys = sorted(by)
    if len(keys) < 2:
        return d, None
    arr = np.array([[sum(by[k]), len(by[k])] for k in keys], float)
    rng = np.random.default_rng(int(boot["seed"]))
    n = int(boot["n_boot"])
    g = np.empty(n)
    for i in range(n):
        s = arr[rng.integers(0, len(keys), len(keys))].sum(axis=0)
        g[i] = s[0] / s[1]
    lv = float(boot["level"])
    lo, hi = np.quantile(g, [(1 - lv) / 2, (1 + lv) / 2])
    return d, [round(float(lo), 5), round(float(hi), 5)]


def judge(comp: dict, rows: list[dict], c: dict, verdict: bool) -> dict:
    n = len({r["block"] for r in rows})
    out = {"id": comp["id"], "challenger": comp["challenger"], "incumbent": comp["incumbent"],
           "checkpoint": comp["checkpoint"], "nights": n}
    if not rows:
        return {**out, "result": "nothing scored yet"}
    d, rng = diff_range(rows, c["boot"])
    held = [r for r in rows if is_holdout(date.fromisoformat(r["date"][:10]), c)]
    hn = len({r["block"] for r in held})
    hd = float(np.mean([(r["pc"] - r["y"]) ** 2 - (r["pi"] - r["y"]) ** 2 for r in held])) if held else None
    out.update(brier_diff=round(d, 5), range_90=rng, holdout_nights=hn,
               holdout_diff=None if hd is None else round(hd, 5))
    harm = comp["id"].endswith("_harm")
    if comp.get("reported_only"):
        res = "reported, never decides"
    elif n < int(c["min_nights"]) or rng is None:
        res = "too few to judge"
    elif not verdict and not harm:
        res = "reported (in season: only the harm rules act)"
    elif not verdict and n < int(c["smoke_alarm_nights"]):
        res = "too few for the smoke alarm"
    elif rng[0] > 0:
        res = "worse"
    elif rng[1] < 0 and verdict:
        res = "better" if hd is not None and hd < 0 and hn >= int(c["min_nights"]) // 2 \
            else "better on the season, holdout too thin"
    else:
        res = "no clear difference"
    out["result"] = res
    if res in ("worse", "better") and comp.get(res):
        out["meaning"] = comp[res]
    return out


# ----- calibration ------------------------------------------------------------------------------
def _rain(r: dict) -> bool:
    return any(w in str(r.get("sig", "")) for w in ("precip", "rain", "qpf"))


def calibration(binary: list[dict], c: dict) -> list[dict]:
    groups: dict[tuple, list[dict]] = {}
    for r in binary:
        groups.setdefault((r["family"], r["issuer"], r["checkpoint"], "rain" if _rain(r) else "all"), []).append(r)
    out = []
    for (fam, iss, cp, kind), rows in sorted(groups.items()):
        n = len({r["block"] for r in rows})
        if n < int(c["calibration_min_cases"]):
            continue
        k, m = int(round(sum(r["y"] for r in rows))), len(rows)
        lo, hi = baserate.wilson(k, m) or (0.0, 1.0)
        mp = float(np.mean([r["p"] for r in rows]))
        out.append({"family": fam, "issuer": iss, "checkpoint": cp, "events": kind, "cases": n,
                    "mean_p": round(mp, 4), "observed": round(k / m, 4), "observed_90": [round(lo, 4), round(hi, 4)],
                    "result": "miscalibrated" if not lo <= mp <= hi else "within range"})
    return out


# ----- JC-104 and behaviour ---------------------------------------------------------------------
def jc104(ladder_dir: Path, lines: list[dict], c: dict) -> dict:
    phys = {ln["night"]: float(ln["y"]) for ln in lines
            if ln.get("kind") == "outcome_phys" and ln.get("checkpoint") == "s" and ln.get("y") is not None}
    rows = []
    for f in sorted(ladder_dir.glob(f"*/ld-*-{c['jc104']['slot']}.json")):   # <night>/ld-<yyyymmdd>-<slot>.json
        night = f.parent.name
        q = (json.loads(f.read_text()).get("shadow_q") or {})
        if night in phys and q.get("s12") is not None and q.get("s18") is not None:
            rows.append({"block": night, "date": night, "pc": float(q["s18"]), "pi": float(q["s12"]), "y": phys[night]})
    n = len(rows)
    out = {"nights": n, "min_nights": int(c["jc104"]["min_nights"])}
    if not rows:
        return {**out, "result": "nothing scored yet"}
    d, rng = diff_range(rows, c["boot"])
    out.update(brier_diff=round(d, 5), range_90=rng)
    out["result"] = ("too few to judge" if n < out["min_nights"]
                     else "flagged: S18 worse than S12, revisit after the season" if d > 0 else "S18 not worse")
    return out


def behaviour(lines: list[dict], as_of: date, c: dict) -> dict:
    kv = config.load("kville")
    first = date.fromisoformat(str(kv["first_tenting_night"]))
    end = max(datetime.fromisoformat(p["end"]).date() for p in kv["periods"].values())
    nights = [first + timedelta(days=i) for i in range((min(as_of, end) - first).days)] if as_of > first else []
    tapped = {ln["night"] for ln in ledger.latest_calls(lines)}
    got = sum(1 for n in nights if n.isoformat() in tapped)
    return {"tenting_nights": len(nights), "tapped": got,
            "share": None if not nights else round(got / len(nights), 3), "target": c["behaviour"]["tap_share"]}


# ----- the report -------------------------------------------------------------------------------
def report(root: Path, cases: Path, ladder_dir: Path, as_of: date, c: dict | None = None) -> dict:
    c = c or cfg()
    lines = ledger.read(root) + scoring.guidance_lines(root)
    binary, _ = scoring.items(lines, cases)
    verdict = as_of > date.fromisoformat(str(c["verdict_after"]))
    comps = [judge(cp, paired(binary, cp["challenger"], cp["incumbent"], cp["family"], cp["checkpoint"]), c, verdict)
             for cp in c["comparisons"]]
    j = jc104(ladder_dir, lines, c)
    cal = calibration(binary, c)
    return {"schema": "season_rules.v1", "season": c["season"], "as_of": as_of.isoformat(),
            "mode": "verdict" if verdict else "smoke alarm", "comparisons": comps,
            "calibration": cal, "jc104": j, "behaviour": behaviour(lines, as_of, c),
            "not_computed": {
                "rule 2 (numeric value)": "CRPS of the TWC 27708 reading at shift start, per mechanism: needs the "
                                          "app readings and per-mechanism moves in kelvin; scored at the verdict.",
                "rule 3 (narrative value)": "Owner's 1-5 ratings of the why line, from the Sunday review."},
            "flags": [x["id"] for x in comps if x["result"] == "worse"]
                     + (["jc104"] if j["result"].startswith("flagged") else [])
                     + [f"calibration:{x['issuer']}:{x['checkpoint']}:{x['events']}" for x in cal
                        if x["result"] == "miscalibrated"]}


def text(r: dict) -> list[str]:
    out = [f"Season rules {r['season']} as of {r['as_of']} ({r['mode']})."]
    for x in r["comparisons"]:
        rng = x.get("range_90")
        out.append(f"- {x['id']}: {x['result']} ({x['nights']} nights"
                   + (f", Brier diff {x['brier_diff']:+.4f}, 90% {rng}" if rng else "") + ")")
    for x in r["calibration"]:
        if x["result"] != "within range":
            out.append(f"- {x['issuer']} {x['checkpoint']} ({x['events']}): {x['result']}, "
                       f"mean {x['mean_p']} vs observed {x['observed']} {x['observed_90']}")
    out.append(f"- JC-104 S18 vs S12: {r['jc104']['result']} ({r['jc104']['nights']} nights)")
    b = r["behaviour"]
    if b["tenting_nights"]:
        out.append(f"- taps: {b['tapped']} of {b['tenting_nights']} tenting nights (target {b['target']:.0%})")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb seasonrules", description=__doc__.splitlines()[0])
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--root", type=Path, default=Path("ledger"))
    ap.add_argument("--cases", type=Path, default=Path("cases"))
    ap.add_argument("--ladder", type=Path, default=Path("ops/runs/ladder"))
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    as_of = date.fromisoformat(a.as_of) if a.as_of else datetime.now(timezone.utc).date()
    r = report(config.ROOT / a.root, config.ROOT / a.cases, config.ROOT / a.ladder, as_of)
    print("\n".join(text(r)))
    if a.write:
        p = config.ROOT / OUT / f"rules-{as_of.isoformat()}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(r, indent=1, sort_keys=True) + "\n")
        print(f"wrote {p.relative_to(config.ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
