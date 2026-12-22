"""Bluebird vs The Weather Channel, live, from the ledger (prereg 2.4 amendment 4; segment 14).

Reads `prediction` (bb_baseline), `twc_forecast` and outcome lines, pairs them by night and
lead, and runs amendment 3's six tests with "the app" = TWC's forecast. During the season the
report is descriptive; `--final` (after the last tenting night) adds the verdicts.

    python -m bb.livecomp [--root ledger] [--final]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from bb import appformula, backtest, cards, config, ledger, vsapp, vsapp2

LEADS = range(1, 8)
CUTOFF_H = 17                     # last forecast of the day used: made before 17:00 ET


def _tz() -> str:
    return config.load("climo")["night"]["tz"]


def made_date(made_utc: str) -> tuple[date, int]:
    t = cards.parse_utc(made_utc, "made_utc").astimezone(ZoneInfo(_tz()))
    return t.date(), t.hour


def k_to_f(k: float) -> float:
    return vsapp.k_to_f(k)


def twc_low_f(line: dict) -> tuple[float | None, str]:
    """Lowest hourly temperature 18:00 to S when the hourly forecast covers the window,
    otherwise the forecast low (amendment 4)."""
    night = date.fromisoformat(line["night"])
    a = backtest.checkpoint_utc(night, "18:00", _tz())
    s = ledger.checkpoint_times(night)["s"]
    hrs = [(cards.parse_utc(t, "hourly"), k) for t, k in line.get("hourly", [])]
    inside = [k for t, k in hrs if a <= t <= s]
    covers = hrs and min(t for t, _ in hrs) <= a and max(t for t, _ in hrs) >= s - timedelta(hours=1)
    if covers and inside:
        return k_to_f(min(inside)), "hourly"
    if line.get("low_k") is not None:
        return k_to_f(line["low_k"]), "low"
    return None, "none"


def latest(lines: list[dict], kind: str, issuer: str) -> dict[tuple[str, int], dict]:
    """The last line per (night, lead) made on its day before the cutoff."""
    out: dict[tuple[str, int], dict] = {}
    for ln in sorted((l for l in lines if l["kind"] == kind and l.get("issuer") == issuer),
                     key=lambda l: l["made_utc"]):
        d, h = made_date(ln["made_utc"])
        lead = (date.fromisoformat(ln["night"]) - d).days + 1
        if h < CUTOFF_H and lead in LEADS:
            out[(ln["night"], lead)] = ln
    return out


def truths(lines: list[dict]) -> dict[str, dict]:
    """{night: {"call": y, "no_reason": bool, "phys": y}} at S (amendment 5): weather graces
    only, programmed nights dropped (marked "programmed"); E_phys is the w32 mixture, unknowns
    left out. The newest line per night wins."""
    out: dict[str, dict] = {}
    for ln in sorted(lines, key=lambda l: l["written_utc"]):
        if ln.get("checkpoint") != "s":
            continue
        t = out.setdefault(ln["night"], {})
        if ln["kind"] == "outcome_call":
            if ln.get("weather") is False and ln["called"]:
                t.pop("call", None)
                t["programmed"] = True
            elif not t.get("programmed"):
                t["call"] = 1.0 if ln["called"] else 0.0
                t["no_reason"] = ln.get("weather") is None
        elif ln["kind"] == "outcome_phys" and ln.get("y") is not None:
            t["phys"] = float(ln["y"])
    return out


def pairs(lines: list[dict], truth: str) -> tuple[list[dict], dict]:
    bb = latest(lines, "prediction", "bb_baseline")
    tw = latest(lines, "twc_forecast", "twc")
    tr = truths(lines)
    counts = {"bb_gap": 0, "no_twc": 0, "no_truth": 0, "programmed": 0, "twc_source": {}}
    theta = appformula.load()[truth]
    items = []
    for (night, d), p in sorted(bb.items()):
        if p.get("status") != "ok":
            counts["bb_gap"] += 1
            continue
        t = tw.get((night, d))
        low, src = twc_low_f(t) if t else (None, "none")
        if low is None:
            counts["no_twc"] += 1
            continue
        if tr.get(night, {}).get("programmed"):
            counts["programmed"] += 1
            continue
        y = tr.get(night, {}).get(truth)
        if y is None:
            counts["no_truth"] += 1
            continue
        counts["twc_source"][f"{d}:{src}"] = counts["twc_source"].get(f"{d}:{src}", 0) + 1
        n = date.fromisoformat(night)
        season = str(n.year if n.month < 7 else n.year + 1)
        bbp = p["q_s"] if truth == "phys" else p["p_raw"]
        paths = p.get("paths", {})
        items.append({"night": night, "lead": d, "bb": float(bbp), "app": vsapp.app1(low), "low_f": round(low, 1),
                      "app_odds": appformula.prob(theta, low), "no_reason": bool(tr[night].get("no_reason")),
                      "app_cold": -low, "y": y, "winter": int(season), "season": season,
                      "storm_ice": max(paths.get("ice", 0), paths.get("snow", 0)) >= 0.2
                      or p.get("dominant") not in ("cold", None)})
    return items, counts


MIN_BLOCKS = 8


def blocks(items: list[dict], cfg: dict) -> tuple[object, str]:
    """Amendment 5: 7-night weeks if there are 8 or more, else 3-night blocks (rough), else none."""
    wk = lambda x: (x["winter"], vsapp2.week_key(x["night"], cfg))
    if len({wk(x) for x in items}) >= MIN_BLOCKS:
        return wk, "7-night weeks"
    b3 = lambda x: (x["winter"], date.fromisoformat(x["night"]).toordinal() // 3)
    if len({b3(x) for x in items}) >= MIN_BLOCKS:
        return b3, "3-night blocks (rough)"
    return None, "too few blocks: descriptive only"


def battery(items: list[dict], final: bool, cfg: dict | None = None) -> dict:
    cfg = cfg or config.load("backtest")
    sc = cfg["score"]
    wk, block_note = blocks(items, cfg)
    final = final and wk is not None

    def t1(xs):
        r = vsapp2.brier_gain_ci(xs, wk, sc) if final else _describe(xs)
        if not final:
            r.pop("ci90", None)
        return r
    res = {"pairs": len(items), "final": final, "blocks": block_note}
    res["t1_per_lead"] = {str(d): t1([x for x in items if x["lead"] == d]) for d in LEADS}
    res["t1_all_leads"] = t1(items)
    by_week: dict[str, list[dict]] = {}
    for x in items:
        ws = vsapp2.week_key(x["night"], cfg)
        if x["lead"] == (date.fromisoformat(x["night"]) - date.fromisoformat(ws)).days + 1:
            by_week.setdefault(f"{x['winter']}|{ws}", []).append(x)
    sp = vsapp2.shift_picking(by_week)
    sp.pop("detail", None)
    res["t2_shift_picking"] = sp
    mid = [x for x in items if 0.3 <= x["bb"] <= 0.7]
    res["t3_coin_flip"] = {"pairs": len(mid),
                           "app_confidently_wrong": _mean([(x["app"] >= 0.5) != (x["y"] >= 0.5) for x in mid]),
                           "bb_mean_p": _mean([x["bb"] for x in mid]), "observed_rate": _mean([x["y"] >= 0.5 for x in mid])}
    idx = {(x["night"], x["lead"]): x for x in items}
    st = {"nights": 0, "flips_bb": 0, "flips_app": 0}
    for night in sorted({x["night"] for x in items}):
        seq = [idx.get((night, d)) for d in range(7, 0, -1)]
        if any(s is None for s in seq):
            continue
        st["nights"] += 1
        st["flips_bb"] += vsapp2.flips([s["bb"] >= 0.5 for s in seq])
        st["flips_app"] += vsapp2.flips([s["app"] >= 0.5 for s in seq])
    res["t4_stability"] = st
    res["t5_storm_ice"] = _describe([x for x in items if x["storm_ice"]])
    res["t6_season_totals"] = sp["season_totals"]
    return res


def _mean(xs) -> float | None:
    return round(float(np.mean(xs)), 3) if len(xs) else None


def _describe(xs: list[dict]) -> dict:
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "brier_bb": round(float(np.mean([(x["bb"] - x["y"]) ** 2 for x in xs])), 4),
            "brier_app": round(float(np.mean([(x["app"] - x["y"]) ** 2 for x in xs])), 4),
            "acc_bb": _mean([(x["bb"] >= 0.5) == (x["y"] >= 0.5) for x in xs]),
            "acc_app": _mean([(x["app"] >= 0.5) == (x["y"] >= 0.5) for x in xs])}


def run(root: Path = ledger.ROOT, final: bool = False) -> dict:
    lines = ledger.read(root)
    out: dict = {"twc_lines": sum(1 for l in lines if l["kind"] == "twc_forecast")}
    if not out["twc_lines"]:
        out["note"] = "no TWC forecasts in the ledger: the comparison did not run (amendment 5 item 6)"
    for truth in ("call", "phys"):
        items, counts = pairs(lines, truth)
        odds = [{**x, "app": x["app_odds"]} for x in items]
        out[truth] = {"counts": counts, "yes_no": battery(items, final), "odds": battery(odds, final)}
        if truth == "call":
            kept = [x for x in odds if not x["no_reason"]]
            out[truth]["odds_without_unreasoned_taps"] = battery(kept, final)["t1_all_leads"]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.livecomp", description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=ledger.ROOT)
    ap.add_argument("--final", action="store_true", help="after the last tenting night: add verdicts")
    ap.add_argument("--out", type=Path, default=Path("out/livecomp.json"))
    args = ap.parse_args(argv)
    res = run(args.root, args.final)
    cards.write_json(args.out, res)
    if res.get("note"):
        sys.stdout.write(res["note"] + "\n")
    for truth in ("call", "phys"):
        for arm in ("yes_no", "odds"):
            r = res[truth][arm]
            a = r["t1_all_leads"]
            line = f"{truth}/{arm}: {r['pairs']} pairs · {r['blocks']}"
            if a.get("n"):
                line += f" · Brier bb {a['brier_bb']} vs TWC {a['brier_app']}"
                if r["final"]:
                    line += f" · gain {a.get('gain')} {a.get('ci90')} · bluebird_wins={a.get('bluebird_wins')}"
            sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
