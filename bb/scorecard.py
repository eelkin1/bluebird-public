"""The Scorecard by season (level 5.3 segment 4, JC-183; replan addendum 5.3, overfitting addendum Y-j).

"Shows skill against NWS, climatology and WeatherNext for each season, so a summer slump shows as
clearly as a winter one." Two parts:

    python -m bb.scorecard [--write]      (reports/scorecard/season.json, season.md and the tab card)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from bb import cards, config, yrscore

ISSUERS = {"nbm": "NWS Blend (NBM)", "members": "Ensemble members", "baseline": "Bluebird baseline (uncalibrated)",
           "wn3": "WeatherNext alone", "clim": "Climatology"}
CLIM_P = 0.20
OUT = Path("reports/scorecard")


def items(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        if r["truth"] is None or not r["lines"] or not r["members"] or not r["nbm"]:
            continue
        y = r["truth"]
        wq = yrscore.wn3_day(r["wn3_hours"], r["kind"]) if r.get("wn3_hours") else None
        nq = {k: r["nbm"][k] for k in ("10", "50", "90")}
        for name, op, thr in yrscore.events_of(r):
            pn = yrscore.p_nbm({"pcts": r["nbm"]}, op, thr)
            m = yrscore.member_chance(r["members"], op, thr)
            if pn is None or m is None:
                continue
            o = float((y < thr) if op == "<" else (y > thr))
            ps = {"nbm": pn, "members": m, "baseline": 0.5 * m + 0.5 * pn, "clim": CLIM_P}
            if r.get("wn3_hours"):
                ps["wn3"] = yrscore.wn3_vote(r["wn3_hours"], r["kind"], op, thr)
            out.append({k: r[k] for k in ("station", "day", "lead", "kind", "season", "not_independent")}
                       | {"line": name, "o": o, "p": ps, "pin_nbm": yrscore.pinball(nq, y),
                          "pin_wn3": yrscore.pinball(wq, y) if wq else None})
    return out


def _bss(its: list[dict], issuer: str, rng_seed: int, n_boot: int, level: float) -> dict:
    its = [i for i in its if issuer in i["p"]]
    if not its:
        return {}
    p = np.array([i["p"][issuer] for i in its])
    c = np.array([CLIM_P] * len(its))
    y = np.array([i["o"] for i in its])
    se, sc = (p - y) ** 2, (c - y) ** 2
    weeks = sorted({yrscore.week(i["day"]) for i in its})
    wk = np.array([weeks.index(yrscore.week(i["day"])) for i in its])
    S = np.bincount(wk, se, len(weeks))
    C = np.bincount(wk, sc, len(weeks))
    rng = np.random.default_rng(rng_seed)
    draws = []
    for _ in range(n_boot):
        cnt = np.bincount(rng.integers(0, len(weeks), len(weeks)), minlength=len(weeks))
        draws.append(1 - (cnt @ S) / max(cnt @ C, 1e-12))
    a = (1 - level) / 2
    return {"brier": round(float(se.mean()), 4), "bss": round(float(1 - se.sum() / sc.sum()), 3),
            "bss_90": [round(float(np.quantile(draws, a)), 3), round(float(np.quantile(draws, 1 - a)), 3)],
            "n": len(its)}


def season_table(its: list[dict]) -> list[dict]:
    bc = config.load("yearround")["bootstrap"]
    groups: dict = {}
    for i in its:
        groups.setdefault((i["station"], i["season"], i["kind"], i["not_independent"]), []).append(i)
    rows = []
    order = {"DJF": 0, "MAM": 1, "JJA": 2, "SON": 3}
    for (st, se, kind, ni), g in sorted(groups.items(), key=lambda kv: (kv[0][0], order[kv[0][1]], kv[0][2], kv[0][3])):
        row = {"station": st, "season": se, "kind": kind, "not_independent": ni, "days": len({i["day"] for i in g}),
               "weeks": len({yrscore.week(i["day"]) for i in g}), "base_rate": round(float(np.mean([i["o"] for i in g])), 3)}
        for iss in ISSUERS:
            if iss != "clim":
                row[iss] = _bss(g, iss, int(bc["seed"]), int(bc["resamples"]), float(bc["range"]))
        row["clim_brier"] = round(float(np.mean([(CLIM_P - i["o"]) ** 2 for i in g])), 4)
        pw = [i for i in g if i["pin_wn3"] is not None]
        row["temp_error_k"] = {"nbm": round(float(np.mean([i["pin_nbm"] for i in pw])), 3) if pw else None,
                               "wn3": round(float(np.mean([i["pin_wn3"] for i in pw])), 3) if pw else None,
                               "n": len(pw)}
        rows.append(row)
    return rows


def live_summary(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    s = json.loads(path.read_text())
    # a forecaster's own odds are judged by bb.standings alone, from 50 spells (ops/prereg/forecaster-records.md)
    return [r for r in s.get("binary", []) if r.get("checkpoint") in ("24h", "start", "afternoon", "evening")
            and not str(r.get("issuer")).startswith("judgment:")]


def _fmt(b: dict) -> str:
    if not b:
        return "n/a"
    return f"{b['bss']:+.2f} [{b['bss_90'][0]:+.2f}, {b['bss_90'][1]:+.2f}]"


def markdown(table: list[dict], live: list[dict], made: str) -> str:
    out = ["# Scorecard by season", "",
           f"Built {made} by `python -m bb.scorecard --write` (level 5.3, JC-183). Code computes every number.", "",
           "## Archive: daily highs and lows, 1-2 days ahead, 2024-25", "",
           "Skill against climatology for the chance of a day colder than 4 in 5 (lows) or warmer than 4 in 5 "
           "(highs) for that date: 0 = no better than climatology, above 0 = better; the bracket is the 90% range "
           "from resampling whole weeks. Temperature error is the average miss over the p10/p50/p90 levels (K). "
           "\"Bluebird baseline\" is half members, half Blend, as live before the 13 Dec high-bias shift (highs at "
           "KBOS and KRDU Mar-Nov are shifted live now; scoring that here would be in-sample).", "",
           "| place | season | kind | days | NWS Blend | members | Bluebird baseline | WeatherNext | temp error NBM / WN3 (K) |",
           "|---|---|---|---|---|---|---|---|---|"]
    for r in table:
        tag = " (not independent)" if r["not_independent"] else ""
        te = r["temp_error_k"]
        tes = f"{te['nbm']:.2f} / {te['wn3']:.2f}" if te["nbm"] is not None else "n/a"
        out.append(f"| {r['station']} | {r['season']}{tag} | {'low' if r['kind'] == 'temp_min' else 'high'} | {r['days']} | "
                   f"{_fmt(r['nbm'])} | {_fmt(r['members'])} | {_fmt(r['baseline'])} | {_fmt(r['wn3'])} | {tes} |")
    out += ["", "F (the calibrated blend now live for Boston highs and lows and Durham highs Mar-Nov) was fitted on this "
            "archive, so scoring it here would flatter it; it is scored live.", "", "## Live (the ledger)", ""]
    if not live:
        out.append("Nothing verified yet.")
    for r in live:
        if "collecting" in r:
            out.append(f"- {r['family']} · {r['issuer']} · {r['checkpoint']}: {r['collecting']}")
        else:
            out.append(f"- {r['family']} · {r['issuer']} · {r['checkpoint']}: {r['n_cases']} cases, Brier "
                       f"{r['brier']:.3f}, said {r['mean_p']:.0%}, happened {r['observed']:.0%}")
    return "\n".join(out) + "\n"


def card(table: list[dict], live: list[dict], now: datetime) -> dict:
    """The Scorecard tab's season card (payload in SI; skill scores are unitless)."""
    rows = [{"place": r["station"], "season": r["season"], "kind": r["kind"], "not_independent": r["not_independent"],
             "skill": {k: (r[k] or {}).get("bss") for k in ("nbm", "members", "baseline", "wn3")},
             "skill_90": {k: (r[k] or {}).get("bss_90") for k in ("nbm", "members", "baseline", "wn3")},
             "temp_error_k": r["temp_error_k"], "days": r["days"]} for r in table]
    lv = [{k: r.get(k) for k in ("family", "issuer", "checkpoint", "n_cases", "brier", "mean_p", "observed", "collecting")}
          for r in live]
    doc = {"card_id": "scorecard/season/archive", "version": 1, "issued_utc": cards.utc_text(now),
           "stale_after_utc": cards.utc_text(now + timedelta(days=8)), "desk_version": cards.desk_version(),
           "writer": "scorecard", "model_runs": [],
           "payload": {"title": "How each forecast source did, by season", "archive": rows, "live": lv,
                       "note": "Archive: 2024-25, 1-2 days ahead, skill vs climatology (0 = no better). Live: the ledger."}}
    return cards.validate_card(doc)


def build(rows: list[dict] | None = None) -> dict:
    its = items(yrscore.frame() if rows is None else rows)
    return {"schema": "scorecard_season.v1", "archive": season_table(its)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.scorecard", description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--card", type=Path, help="also add the tab card to this batch file")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    out = config.ROOT / OUT
    s = build()
    live = live_summary(out / "live.json")
    md = markdown(s["archive"], live, cards.utc_text(now))
    print(md)
    if a.write:
        out.mkdir(parents=True, exist_ok=True)
        (out / "season.json").write_text(json.dumps(s, indent=1, sort_keys=True) + "\n")
        (out / "season.md").write_text(md)
    if a.card:
        cards.add_to_batch(a.card, card(s["archive"], live, now))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
