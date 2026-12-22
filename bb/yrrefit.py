"""Highs refit (level 5.3 segments 5-6, ops/prereg/5.3-highs-refit.md, JC-184).

R1: F (the calibrated blend, members' highs from instants) vs Fx (the same model refitted with the
members' highs read with their in-window period maxima).
R2: G (uncalibrated: half members with maxima, half NBM) vs Gb (each centre's members shifted by that
centre's bias at that station and season, from the fit fold, shrunk by n / (n + shrink_n)).

    python -m bb.yrrefit [--out reports/yearround_refit]     writes .json and .md
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from bb import config, yrframe, yrlive, yrmaxcheck, yrscore
from bb.yrscore import Phi, brier, boot_gain, emos_fit, emos_predict, events_of, member_chance, p_nbm, predictors, sane

KIND = "temp_max"
SHRINK_N = 20          # prereg 4: fixed before the data was read, never tuned


def with_maxima(rows: list[dict], root: Path | None = None, c: dict | None = None) -> list[dict]:
    """Frame rows (highs) with a second member set `members_x` read with period maxima."""
    after = {(r["station"], r["issue_day"], r["lead"]): {s: {m: round(v, 3) for m, v in mv.items()}
                                                          for s, mv in r["vals_after"].items()}
             for r in yrmaxcheck.rows(root, c)}
    out = []
    for r in rows:
        if r["kind"] != KIND:
            continue
        mx = after.get((r["station"], r["issue_day"], r["lead"]))
        if mx:
            out.append(r | {"members_x": mx})
    return out


def _p(fit_mu: float, sig: float, op: str, thr: float) -> float:
    z = float(Phi((thr - fit_mu) / sig))
    return z if op == "<" else 1 - z


def _o(y: float, op: str, thr: float) -> bool:
    return (y < thr) if op == "<" else (y > thr)


def _base(r: dict) -> dict:
    return {k: r[k] for k in ("station", "day", "lead", "kind", "season", "not_independent")}


def r1(rows: list[dict], c: dict) -> dict:
    live = yrlive.fits() or {}
    out = {}
    for st in c["stations"]:
        rs = []
        for r in rows:
            if r["station"] != st or r["truth"] is None or not r["lines"]:
                continue
            x, xx = predictors(r), predictors(r | {"members": r["members_x"]})
            if x is not None and xx is not None:
                rs.append(r | {"year": int(r["day"][:4]), "xF": x, "xX": xx})
        items, fits = [], []
        for fold in yrframe.folds(c):
            train = [r for r in rs if r["year"] == fold["fit"] and not r["not_independent"]]
            test = [r for r in rs if r["year"] == fold["score"]]
            fF = emos_fit([r | {"x": r["xF"]} for r in train], c)
            fX = emos_fit([r | {"x": r["xX"]} for r in train], c)
            fits.append({"fold": fold, "sane_F": sane(fF, c), "sane_Fx": sane(fX, c),
                         "offset_F": yrscore.effective_offsets(fF), "offset_Fx": yrscore.effective_offsets(fX)})
            muF, sF = emos_predict(fF, [r | {"x": r["xF"]} for r in test], c)
            muX, sX = emos_predict(fX, [r | {"x": r["xX"]} for r in test], c)
            for r, a, b, d, e in zip(test, muF, sF, muX, sX):
                for name, op, thr in events_of(r):
                    o = _o(r["truth"], op, thr)
                    pF, pX = _p(a, b, op, thr), _p(d, e, op, thr)
                    items.append(_base(r) | {"line": name, "o": o, "F": pF, "Fx": pX,
                                             "bs_F": brier(pF, o), "bs_Fx": brier(pX, o),
                                             "err_F": float(a - r["truth"]), "err_Fx": float(d - r["truth"])})
        dec = [i for i in items if not i["not_independent"]]
        gain = boot_gain(dec, "F", "Fx", c)
        live_seasons = (live.get(f"{st} {KIND}") or {}).get("seasons", [])
        all_sane = all(f["sane_F"] and f["sane_Fx"] for f in fits)
        passes = gain["lo"] is not None and gain["lo"] > 0 and all_sane and bool(live_seasons)
        out[st] = {"passes": bool(passes), "brier_gain_Fx_over_F": gain, "sanity_ok": all_sane,
                   "live_F_seasons": live_seasons, "seasons": _by_season(dec, "F", "Fx"), "fits": fits,
                   "not_independent_reported": boot_gain([i for i in items if i["not_independent"]], "F", "Fx", c)}
    return out


def _by_season(items: list[dict], a: str, b: str) -> dict:
    out = {}
    for se in yrscore.SEASONS:
        its = [i for i in items if i["season"] == se]
        if its:
            row = {"n": len(its), f"brier_{a}": round(float(np.mean([i[f"bs_{a}"] for i in its])), 5),
                   f"brier_{b}": round(float(np.mean([i[f"bs_{b}"] for i in its])), 5)}
            if f"err_{a}" in its[0]:
                row[f"bias_{a}_k"] = round(float(np.mean([i[f"err_{a}"] for i in its])), 3)
                row[f"bias_{b}_k"] = round(float(np.mean([i[f"err_{b}"] for i in its])), 3)
            out[se] = row
    return out


def centre_bias(train: list[dict], shrink_n: int = SHRINK_N) -> dict[tuple[str, str], dict]:
    """(source, season) -> raw bias, n and the shrunk bias, from member-mean day highs minus truth."""
    acc: dict[tuple[str, str], list[float]] = {}
    for r in train:
        for src, mv in r["members_x"].items():
            if mv:
                acc.setdefault((src, r["season"]), []).append(sum(mv.values()) / len(mv) - r["truth"])
    return {k: {"raw_k": float(np.mean(v)), "n": len(v), "shrunk_k": float(np.mean(v)) * len(v) / (len(v) + shrink_n)}
            for k, v in acc.items()}


def shifted(members: dict, season: str, bias: dict) -> dict:
    return {src: {m: v - (bias.get((src, season)) or {}).get("shrunk_k", 0.0) for m, v in mv.items()}
            for src, mv in members.items()}


def r2(rows: list[dict], c: dict) -> dict:
    out = {}
    for st in c["stations"]:
        rs = [r | {"year": int(r["day"][:4])} for r in rows
              if r["station"] == st and r["truth"] is not None and r["lines"] and r["nbm"] and r["members_x"]]
        items, biases = [], []
        for fold in yrframe.folds(c):
            train = [r for r in rs if r["year"] == fold["fit"] and not r["not_independent"]]
            test = [r for r in rs if r["year"] == fold["score"]]
            b = centre_bias(train)
            biases.append({"fold": fold, "bias": {f"{s} {se}": {k: round(v, 3) if isinstance(v, float) else v
                                                                 for k, v in d.items()} for (s, se), d in sorted(b.items())}})
            for r in test:
                mb = shifted(r["members_x"], r["season"], b)
                for name, op, thr in events_of(r):
                    pn = p_nbm({"pcts": r["nbm"]}, op, thr)
                    g, gb = member_chance(r["members_x"], op, thr), member_chance(mb, op, thr)
                    if pn is None or g is None or gb is None:
                        continue
                    o = _o(r["truth"], op, thr)
                    G, Gb = 0.5 * g + 0.5 * pn, 0.5 * gb + 0.5 * pn
                    items.append(_base(r) | {"line": name, "o": o, "G": G, "Gb": Gb,
                                             "bs_G": brier(G, o), "bs_Gb": brier(Gb, o)})
        dec = [i for i in items if not i["not_independent"]]
        gain = boot_gain(dec, "G", "Gb", c)
        seasons = _by_season(dec, "G", "Gb")
        passes = gain["lo"] is not None and gain["lo"] > 0
        ok = [k for k, v in seasons.items() if v["brier_Gb"] <= v["brier_G"]] if passes else []
        out[st] = {"passes": bool(passes), "ship_seasons": ok, "brier_gain_Gb_over_G": gain, "seasons": seasons,
                   "biases": biases,
                   "not_independent_reported": {"gain": boot_gain([i for i in items if i["not_independent"]], "G", "Gb", c),
                                                "seasons": _by_season([i for i in items if i["not_independent"]], "G", "Gb")}}
    return out


def all_years_bias(rows: list[dict], st: str) -> dict:
    """The live per-centre shift, fitted on every decision day at the station (used only if R2 passes)."""
    b = centre_bias([r for r in rows if r["station"] == st and r["truth"] is not None and not r["not_independent"]])
    return {f"{s} {se}": round(d["shrunk_k"], 3) for (s, se), d in sorted(b.items())}


def _f(k: float | None) -> str:
    return "n/a" if k is None else f"{k * 1.8:+.1f} °F"


def markdown(res: dict) -> str:
    L = ["# Highs refit (level 5.3, ops/prereg/5.3-highs-refit.md)", "",
         f"Rows: {res['n_rows']} highs (KBOS, KRDU; leads 1-2) with members' period maxima. Seen data (slice Y): a "
         "cross-fit comparison, not an independent test. KRDU 1 Dec-15 Mar reported, never decides.", "",
         "## R1: F (instants) vs Fx (with period maxima)", "",
         "| Station | Brier gain Fx over F (90% range) | Passes | Live F seasons |", "|---|---|---|---|"]
    for st, v in res["r1"].items():
        g = v["brier_gain_Fx_over_F"]
        L.append(f"| {st} | {g['point']} ({g['lo']} to {g['hi']}), {g['n_items']} items | "
                 f"{'yes' if v['passes'] else 'no'} | {', '.join(v['live_F_seasons']) or 'none'} |")
    L += ["", "Mean error of the fitted mean by season (F, Fx):", ""]
    for st, v in res["r1"].items():
        L.append(f"- {st}: " + "; ".join(f"{se} {_f(s.get('bias_F_k'))} / {_f(s.get('bias_Fx_k'))}"
                                          for se, s in v["seasons"].items()))
    L += ["", "## R2: G vs Gb (per-centre high bias)", "",
          "| Station | Brier gain Gb over G (90% range) | Passes | Seasons that pass the guard |", "|---|---|---|---|"]
    for st, v in res["r2"].items():
        g = v["brier_gain_Gb_over_G"]
        L.append(f"| {st} | {g['point']} ({g['lo']} to {g['hi']}), {g['n_items']} items | "
                 f"{'yes' if v['passes'] else 'no'} | {', '.join(v['ship_seasons']) or 'none'} |")
    L += ["", "Per-centre bias (shrunk, member-mean high minus observed), fold 'fit 2025':", ""]
    for st, v in res["r2"].items():
        b = v["biases"][-1]["bias"]
        L.append(f"- {st}: " + "; ".join(f"{k} {_f(d['shrunk_k'])} (n {d['n']})" for k, d in b.items()))
    L += ["", "KRDU winter (not independent, reported only): R1 gain "
          f"{res['r1'].get('KRDU', {}).get('not_independent_reported', {}).get('point')}, R2 gain "
          f"{res['r2'].get('KRDU', {}).get('not_independent_reported', {}).get('gain', {}).get('point')}.", ""]
    return "\n".join(L)


def run(root: Path | None = None, c: dict | None = None) -> dict:
    c = c or yrscore._yr()
    rows = with_maxima(yrscore.frame(root, c), root, c)
    return {"prereg": "ops/prereg/5.3-highs-refit.md", "n_rows": len(rows), "r1": r1(rows, c), "r2": r2(rows, c),
            "live_bias_if_r2_passes": {st: all_years_bias(rows, st) for st in c["stations"]}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.yrrefit")
    ap.add_argument("--out", default="reports/yearround_refit")
    a = ap.parse_args(argv)
    res = run()
    out = config.ROOT / a.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".json").write_text(json.dumps(res, indent=1, default=str) + "\n")
    out.with_suffix(".md").write_text(markdown(res) + "\n")
    print(markdown(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
