"""Live G read members' daily highs from 3-hourly instants, which miss the afternoon peak. F3 adds
the period maxima (GEFS TMAX 6 h, ECMWF mx2t3 3 h). This scores the change on slice Y: every 3rd
thinned issue day (`bb.yrpull maxima`), days 1-2, KBOS and KRDU, highs only.

- before: members' highs from instants (as the archive frame and live G until F3);
- after: the same members with their in-window period maxima added (as live G after F3).
  A source's maxima count only when they come from the same run as its instants.

Reported per station and season: the members' mean error (centre-weighted member mean minus the
observed high), and G's Brier score on the two climate lines (G = half members, half NBM, as T1).
ECMWF published no mx2t3 before late 2024, so earlier days improve through GEFS only.

    python -m bb.yrmaxcheck      writes reports/yearround_maxima.json and .md
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from bb import config, events, units, yrframe, yrscore


def _maxima(root: Path, c: dict) -> dict:
    return {(r["source"], r["issue_day"]): r
            for r in yrscore._load(root / c["maxima"]["dir"], "yrpull_maxima.v1")}


def member_vals(paths: list[events.MemberPath], D: date) -> dict[str, dict[str, float]]:
    s, e = yrscore.day_window(D)
    ev = events.Event("x", "temp_max", ">", 0.0, s, e, 0, 0, "")
    out: dict[str, dict[str, float]] = {}
    for p in paths:
        v = events.member_value(p, ev)
        if v is not None:
            out.setdefault(p.source, {})[p.member] = v
    return out


def centre_mean(vals: dict[str, dict[str, float]]) -> float:
    return sum(sum(v.values()) / len(v) for v in vals.values()) / len(vals)


def rows(root: Path | None = None, c: dict | None = None) -> list[dict]:
    c = c or yrscore._yr()
    root = root or config.ROOT
    obs = root / c["obs"]["dir"]
    mem = {(r["source"], r["issue_day"]): r for r in yrscore._load(root / c["members"]["dir"], "yrpull_members.v1")}
    nbm = {r["issue_day"]: r for r in yrscore._load(root / c["nbm_dir"], "yrpull_nbm.v1")}
    mx = _maxima(root, c)
    days = sorted({d for (_, d) in mx})
    out = []
    for st in c["stations"]:
        a, cl = yrscore.asos(st, obs), yrscore.cli(st, obs)
        for di in days:
            before, after, used = [], [], []
            for src in c["members"]["sources"]:
                rec = mem.get((src, di))
                if not rec:
                    continue
                paths = yrscore.member_paths(rec, st)
                before += paths
                m = mx.get((src, di))
                pm = ((m or {}).get("by_station", {}).get(st) or {}).get("period_max_end") or {}
                if m and m.get("init") == rec["init"] and pm:
                    raw = {"source": src, "init_utc": rec["init"], "native_step_h": rec["native_step_h"],
                           "inst": rec["by_station"][st]["inst"],
                           "period_min_end": rec["by_station"][st].get("period_min_end") or {},
                           "period_max_end": pm}
                    after += events.from_ens(raw, yrscore._ev_cfg())
                    used.append(src)
                else:
                    after += paths
            if not before:
                continue
            for lead in c["leads_days"]:
                D = date.fromisoformat(di) + timedelta(days=int(lead))
                y, _ = yrscore.truth(cl, a, D, "temp_max")
                vb, va = member_vals(before, D), member_vals(after, D)
                if y is None or "gefs" not in vb:
                    continue
                ne = yrscore.nbm_entry(nbm.get(di), st, D, "temp_max")
                out.append({"station": st, "issue_day": di, "lead": int(lead), "day": D.isoformat(),
                            "season": yrframe.season(D, c), "truth": y, "maxima_from": used,
                            "err_before": centre_mean(vb) - y, "err_after": centre_mean(va) - y,
                            "gefs_before": centre_mean({"g": vb["gefs"]}) - y,
                            "gefs_after": centre_mean({"g": va["gefs"]}) - y,
                            "vals_before": vb, "vals_after": va, "nbm": ne["pcts"] if ne else None,
                            "lines": yrscore.lines(a, D, "temp_max", c)})
    return out


def _brier(r: dict, which: str) -> list[float]:
    if not r["nbm"] or not r["lines"]:
        return []
    out = []
    lo, hi = r["lines"]
    for op, thr in (("<", lo), (">", hi)):
        pn = yrscore.p_nbm({"pcts": r["nbm"]}, op, thr)
        m = yrscore.member_chance(r[f"vals_{which}"], op, thr)
        if pn is None or m is None:
            continue
        o = (r["truth"] < thr) if op == "<" else (r["truth"] > thr)
        out.append(yrscore.brier(0.5 * m + 0.5 * pn, o))
    return out


def summarise(rs: list[dict]) -> dict:
    def block(sel: list[dict]) -> dict:
        if not sel:
            return {"n": 0}
        bb_, ba = [], []
        for r in sel:
            bb_ += _brier(r, "before")
            ba += _brier(r, "after")
        mean = lambda xs: round(sum(xs) / len(xs), 3) if xs else None    # noqa: E731
        return {"n": len(sel), "bias_before_k": mean([r["err_before"] for r in sel]),
                "bias_after_k": mean([r["err_after"] for r in sel]),
                "mae_before_k": mean([abs(r["err_before"]) for r in sel]),
                "mae_after_k": mean([abs(r["err_after"]) for r in sel]),
                "gefs_bias_before_k": mean([r["gefs_before"] for r in sel]),
                "gefs_bias_after_k": mean([r["gefs_after"] for r in sel]),
                "with_ecmwf_maxima": sum("ecmwf" in r["maxima_from"] for r in sel),
                "brier_G_before": mean(bb_), "brier_G_after": mean(ba), "brier_items": len(ba)}
    by = {}
    for st in sorted({r["station"] for r in rs}):
        sel = [r for r in rs if r["station"] == st]
        by[st] = {"all": block(sel), **{s: block([r for r in sel if r["season"] == s]) for s in ("DJF", "MAM", "JJA", "SON")}}
    ec = {}
    for st in sorted({r["station"] for r in rs}):
        sel = [r for r in rs if r["station"] == st and "ecmwf" in r["maxima_from"] and "ecmwf" in r["vals_before"]]
        if sel:
            ec[st] = {"n": len(sel),
                      "before_k": round(sum(centre_mean({"e": r["vals_before"]["ecmwf"]}) - r["truth"] for r in sel) / len(sel), 3),
                      "after_k": round(sum(centre_mean({"e": r["vals_after"]["ecmwf"]}) - r["truth"] for r in sel) / len(sel), 3)}
    return {"schema": "yearround_maxima.v1", "rows": len(rs), "days": len({r["issue_day"] for r in rs}), "by": by,
            "ecmwf": ec}


def render(res: dict) -> str:
    f = units.render_delta
    out = ["# Members' daily highs: instants vs period maxima (4.4a review F3)", "",
           f"Slice Y subsample: {res['days']} issue days spread over 2024-2025 (every 6th thinned day, plus 4 from a",
           f"first every-3rd run that was stopped for time), days 1-2, {res['rows']} rows.",
           "Bias = members' mean high (one vote per centre) minus the observed high. Brier = G on the two climate",
           "lines (half members, half NBM, as T1); lower is better.", "",
           "| Station | Season | Days | Bias before | Bias after | Abs error before | after | Brier G before | after |",
           "|---|---|---|---|---|---|---|---|---|"]
    for st, b in res["by"].items():
        for s, x in b.items():
            if not x.get("n"):
                continue
            out.append(f"| {st} | {s} | {x['n']} | {f(x['bias_before_k'])} | {f(x['bias_after_k'])} | "
                       f"{units.render_delta(x['mae_before_k'], sign=False)} | {units.render_delta(x['mae_after_k'], sign=False)} | "
                       f"{x['brier_G_before']} | {x['brier_G_after']} |")
    out += ["", "GEFS alone (bias before -> after):"]
    for st, b in res["by"].items():
        x = b["all"]
        out.append(f"- {st}: {f(x['gefs_bias_before_k'])} -> {f(x['gefs_bias_after_k'])}; "
                   f"{x['with_ecmwf_maxima']} of {x['n']} rows also had ECMWF maxima (mx2t3 is published from late 2024)")
    for st, e in res.get("ecmwf", {}).items():
        out.append(f"- ECMWF alone at {st}, rows with its maxima: {f(e['before_k'])} -> {f(e['after_k'])} ({e['n']} rows)")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    res = summarise(rows())
    rep = config.ROOT / "reports"
    (rep / "yearround_maxima.json").write_text(json.dumps(res, indent=1, sort_keys=True) + "\n")
    (rep / "yearround_maxima.md").write_text(render(res))
    print(render(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
