"""E_call replay, ranking skill and the offset cross-check (level 2.3 segment 11).

Implements `ops/prereg/2.3-calibration.md` section 12 on the 47 observable labelled nights of
2024-25 and 2025-26 (`data/kville/history/derived/kville_nights_labels_v2.csv`). Nothing is
fitted to the grace labels: the forecasts are the shipped backtest probabilities, each night
predicted by the fold that leaves out its winter. Nothing here gates Stage 2.
"""

from __future__ import annotations

import csv
import json
import math
from datetime import date, timedelta
from statistics import NormalDist

import numpy as np

from bb import backtest, btens, btfit, btlead, btleadfit, btnbm, btscore, config, history_check, units

ND = NormalDist()


def _cfg() -> dict:
    return config.load("backtest")


# ----- labels and weeks ------------------------------------------------------------------
def labels(cfg: dict | None = None) -> list[dict]:
    cfg = cfg or _cfg()
    with open(config.ROOT / cfg["ecall"]["labels"], newline="") as f:
        return list(csv.DictReader(f))


def observable(labs: list[dict]) -> list[dict]:
    return [r for r in labs if r["label_weather_shift"] in ("0", "1")]


def week_of(d: date, cfg: dict | None = None) -> int:
    m, dd = map(int, (cfg or _cfg())["ecall"]["week_first_mmdd"].split("-"))
    return (d - date(d.year, m, dd)).days // 7


def week_start(d: date, cfg: dict | None = None) -> date:
    m, dd = map(int, (cfg or _cfg())["ecall"]["week_first_mmdd"].split("-"))
    return date(d.year, m, dd) + timedelta(days=7 * week_of(d, cfg))


def extra_nights(cfg: dict | None = None) -> list[date]:
    e = (cfg or _cfg())["ecall"]["extra_nights"]
    a, b = date.fromisoformat(e["first"]), date.fromisoformat(e["last"])
    return [a + timedelta(days=i) for i in range((b - a).days + 1)]


def blocks(labs: list[dict]) -> dict[str, str]:
    """Bootstrap block per night: its spell, or the night itself outside any spell."""
    return {r["night_ET"]: (f"spell{r['spell_id']}" if r["spell_id"] else r["night_ET"]) for r in labs}


# ----- forecasts -------------------------------------------------------------------------
def _extra_csv(name: str, cfg: dict) -> list[dict]:
    p = config.ROOT / cfg["ecall"]["out_dir"] / name
    if not p.exists():
        return []
    with open(p, newline="") as f:
        return list(csv.DictReader(f))


class Inputs:
    """Stored raw rows plus the extra nights, and a nights table that includes the extras."""

    def __init__(self, cfg: dict | None = None):
        cfg = cfg or _cfg()
        self.cfg = cfg
        self.raw = btscore.Raw(cfg)
        num = lambda rows: [dict(r, value=float(r["value"]) if r["value"] else None) for r in rows]
        self.raw.nbm += num(_extra_csv("nbm_extra.csv", cfg))
        self.raw.ens += num(_extra_csv("gefs_extra.csv", cfg))
        self.raw.ens += num(_extra_csv("ecmwf_extra.csv", cfg))   # model B's input on the extra nights
        self.raw.obs |= btfit.obs_so_far(cfg, extra_nights(cfg))
        self.lead = btleadfit.load_raw(cfg) + [dict(r, lead=int(r["lead"])) for r in num(_extra_csv("lead_extra.csv", cfg))]
        with open(config.ROOT / cfg["out_dir"] / "nights.csv", newline="") as f:
            self.nights = {r["night"]: r for r in csv.DictReader(f)}
        for d in extra_nights(cfg):
            row = {"night": d.isoformat(), "winter": str(d.year), "week": str(week_of(d, cfg))}
            for c in backtest.CPS:
                row |= {f"y_krdu_{c}": "", f"y_rtma_{c}": "", f"krdu_min_{c}_k": ""}
            self.nights.setdefault(d.isoformat(), row)

    def night1_table(self, lines: dict) -> list[dict]:
        return btfit.table(self.cfg, nbm_rows=btnbm.features(self.raw.nbm, lines=lines),
                           ens_rows=btens.features(self.raw.ens, lines=lines), obs=self.raw.obs,
                           line_k=lines["h32"], nights=self.nights)


def _nodes(cfg: dict) -> list[tuple[float, float]]:
    off = config.load("climo")["proxy"]["baseline_offset"]
    return [(off["mean_k"] + d, w) for d, w in btscore.gh_nodes(off["sd_k"], cfg["score"]["gh_points"])]


def night1_shipped(inp: Inputs, iss: str, want: set[str]) -> dict[str, float]:
    """"""
    out: dict[str, float] = {}
    for v in btfit.shipped_variants(inp.cfg):
        out |= {n: p for n, p in _night1_variant(inp, iss, want - set(out), v).items()}
    return out


def _night1_variant(inp: Inputs, iss: str, want: set[str], variant: str) -> dict[str, float]:
    cfg = inp.cfg
    names = btfit.inputs(variant, iss)
    base = backtest.lines_k()
    from bb import btstack
    table = [r for r in btfit.table(cfg) if r["issuance"] == iss]
    station = None
    if "wn3" in names:          # C or S (JC-90, prereg A2): x_wn3 from the night-1 archive pull
        from bb import btwn3
        station = btwn3.load_station(None)
        table = btwn3.add_wn3(table, station, bcfg=cfg)
    models = btstack.lowo_variant_models(variant, table, iss, "s", cfg)
    out, hits = {}, {}
    nodes = _nodes(cfg)
    for delta, wt in nodes:
        lines = btscore.moved(base, -delta)
        rows = [r for r in inp.night1_table(lines) if r["issuance"] == iss and r["night"] in want]
        if station is not None:
            from bb import btwn3
            rows = btwn3.add_wn3(rows, station, lines, bcfg=cfg)
        rows = [r for r in rows if all(r.get(k) is not None for k in btfit.columns(names, "s"))]
        for w, m in models.items():
            te = [r for r in rows if r["winter"] == w]
            if te:
                for r, p in zip(te, m.predict(btfit.matrix(te, names, "s"))):
                    out[r["night"]] = out.get(r["night"], 0.0) + wt * float(p)
                    hits[r["night"]] = hits.get(r["night"], 0) + 1
    return {n: p for n, p in out.items() if hits[n] == len(nodes)}


def leads_shipped(inp: Inputs, want: set[tuple[str, int]]) -> dict[tuple[str, int], float]:
    """Pooled nights 2-7 shipped at S for the wanted (night, lead) pairs (fold by winter)."""
    cfg = inp.cfg
    base = backtest.lines_k()
    from bb import gracerun
    lv = gracerun.lead_variants(cfg)
    out: dict = {}
    for v in lv:
        out |= _leads_variant(inp, want - set(out), v, cfg, base)
    return out


def _leads_variant(inp: Inputs, want: set, variant: str, cfg: dict, base: dict) -> dict:
    inputs = btleadfit.INPUTS
    grid = None
    table = btleadfit.table(btleadfit.load_raw(cfg), cfg=cfg)
    if variant == "C":          # nights 2-7 + WN3 grid temperature (JC-90 verdict, amendment A1)
        from bb import btwn3lead
        inputs, grid = btwn3lead.C_IN, btwn3lead.load_grid(None)
        table = btwn3lead.add_wn3(table, grid, "s")
    train = btleadfit.usable(table, "s", inputs)
    _, models = btleadfit.lowo(train, "s", cfg, inputs)
    out, hits = {}, {}
    nodes = _nodes(cfg)
    for delta, wt in nodes:
        lines = btscore.moved(base, -delta)
        rows = [r for r in btleadfit.table(inp.lead, lines, cfg, nights=inp.nights) if (r["night"], r["lead"]) in want]
        if grid is not None:
            from bb import btwn3lead
            rows = btwn3lead.add_wn3(rows, grid, "s", lines)
        rows = [r for r in rows if all(r[f"x_{k}"] is not None for k in inputs)]
        for w, m in models.items():
            te = [r for r in rows if r["winter"] == w]
            if te:
                for r, p in zip(te, m.predict(te)):
                    k = (r["night"], r["lead"])
                    out[k] = out.get(k, 0.0) + wt * float(p)
                    hits[k] = hits.get(k, 0) + 1
    return {k: p for k, p in out.items() if hits[k] == len(nodes)}


# ----- scores ----------------------------------------------------------------------------
def spell_boot(stat, items: list, block_of, n: int, seed: int, level: float) -> tuple[float, float]:
    keys = sorted({block_of(x) for x in items})
    groups = {k: [x for x in items if block_of(x) == k] for k in keys}
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n):
        pick = [x for j in rng.integers(0, len(keys), len(keys)) for x in groups[keys[j]]]
        v = stat(pick)
        if v is not None and not math.isnan(v):
            vals.append(v)
    a = (1 - level) / 2
    return float(np.quantile(vals, a)), float(np.quantile(vals, 1 - a))


def replay(p: dict[str, float], labs: list[dict], iss_key: str, clim: dict[str, float], cfg: dict) -> dict:
    sc = cfg["score"]
    blk = blocks(labs)
    obs = observable(labs)
    decided = [r for r in obs if r[iss_key] == "1"]
    items = [(r["night_ET"], p[r["night_ET"]], float(r["label_weather_shift"]), clim[r["night_ET"]])
             for r in obs if r[iss_key] != "1" and r["night_ET"] in p]
    missing = [r["night_ET"] for r in obs if r[iss_key] != "1" and r["night_ET"] not in p]
    y = np.array([x[2] for x in items])
    base_rate = float(y.mean())

    def bss_vs(ref):
        def f(xs):
            yy = np.array([x[2] for x in xs]); pp = np.array([x[1] for x in xs])
            rr = np.array([ref(x, xs) for x in xs])
            d = ((rr - yy) ** 2).sum()
            return float(1 - ((pp - yy) ** 2).sum() / d) if d > 0 else float("nan")
        return f

    clim_ref = bss_vs(lambda x, xs: x[3])
    rate_ref = bss_vs(lambda x, xs: float(np.mean([z[2] for z in xs])))
    boot = lambda f: spell_boot(f, items, lambda x: blk[x[0]], sc["n_boot"], sc["seed"], sc["level"])
    pp = np.array([x[1] for x in items])
    t = btscore.track_record(pp, y)
    return {"scored": len(items), "decided": len(decided), "observable": len(obs), "missing_inputs": missing,
            "brier": round(btscore.brier(pp, y), 4), "graced_rate": round(base_rate, 3),
            "mean_p": round(float(pp.mean()), 3), "cal_large": round(float(pp.mean() - base_rate), 3),
            "bss_clim": round(clim_ref(items), 3), "bss_clim_90": [round(v, 3) for v in boot(clim_ref)],
            "bss_rate": round(rate_ref(items), 3), "bss_rate_90": [round(v, 3) for v in boot(rate_ref)],
            "track": t, "nights": [{"night": n, "p": round(q, 3), "graced": int(g)} for n, q, g, _ in items]}


def ranking(p_week: dict[str, float], labs: list[dict], cfg: dict) -> dict:
    """Mean over weeks of (grace rate of the top-k nights - the week's grace rate)."""
    ec, sc = cfg["ecall"], cfg["score"]
    blk = blocks(labs)
    items = [(r["night_ET"], p_week[r["night_ET"]], float(r["label_weather_shift"]),
              week_start(date.fromisoformat(r["night_ET"]), cfg).isoformat())
             for r in observable(labs) if r["night_ET"] in p_week]

    def stat(xs):
        weeks = {}
        for i, x in enumerate(xs):
            weeks.setdefault(x[3], []).append((x, i))
        vals = []
        for wk, mem in weeks.items():
            if len(mem) < ec["min_week_nights"]:
                continue
            top = sorted(mem, key=lambda m: (-m[0][1], m[0][0], m[1]))[: ec["top_k"]]
            vals.append(np.mean([m[0][2] for m in top]) - np.mean([m[0][2] for m in mem]))
        return float(np.mean(vals)) if vals else float("nan")

    per_week = {}
    for x in items:
        per_week.setdefault(x[3], []).append(x)
    rows = []
    for wk, mem in sorted(per_week.items()):
        top = sorted(mem, key=lambda x: (-x[1], x[0]))[: ec["top_k"]]
        rows.append({"week": wk, "nights": len(mem), "graced": int(sum(x[2] for x in mem)),
                     "top": [x[0] for x in top], "top_graced": int(sum(x[2] for x in top)),
                     "counted": len(mem) >= ec["min_week_nights"]})
    lo, hi = spell_boot(stat, items, lambda x: blk[x[0]], sc["n_boot"], sc["seed"], sc["level"])
    return {"skill": round(stat(items), 3), "skill_90": [round(lo, 3), round(hi, 3)], "weeks": rows,
            "nights_ranked": len(items)}


def non_temperature_nights(cfg: dict | None = None) -> list[str]:
    """Graced nights whose stated reason is not temperature (storm, tents down, snow, ice-but-
    warm, a game): JC-14 condition 1. Patterns are config (`ecall.non_temperature_patterns`)."""
    import re
    cfg = cfg or _cfg()
    pats = [re.compile(p, re.I) for p in cfg["ecall"]["non_temperature_patterns"]]
    return sorted(r["night_ET"] for r in labels(cfg)
                  if r["label_weather_shift"] == "1" and any(p.search(r["wx_reasons"]) for p in pats))


def offset_check(cfg: dict | None = None, drop: set[str] | None = None) -> dict:
    """R8: interval-censored app-minus-KRDU offset (K) from graced and checked-tented nights."""
    cfg = cfg or _cfg()
    drop = drop or set()
    ec = cfg["ecall"]
    labs = {r["night_ET"]: r for r in labels(cfg)}
    line = backtest.lines_k()["h32"]
    use = []
    for f in history_check.build()["facts"]:
        lab = labs[f["night"]]
        if f["label"] is None or f["krdu_min_to_s_k"] is None or f["night"] in drop:
            continue
        if f["label"] == 0 and int(lab["n_checks_18_08"] or 0) == 0:
            continue
        use.append((f["night"], f["label"], f["krdu_min_to_s_k"]))
    a0, a1, step = ec["offset_grid_k"]
    grid = np.arange(a0, a1 + step / 2, step)
    sig = float(config.load("climo")["proxy"]["baseline_offset"]["sd_k"])
    out = {"nights": len(use), "graced": sum(1 for u in use if u[1] == 1),
           "tented_checked": sum(1 for u in use if u[1] == 0), "sigma_k": sig, "fits": {}}
    for a in ec["allowances_k"]:
        ll = np.array([sum(math.log(max(1e-300, ND.cdf((line + a - m - o) / sig) if g == 1
                                        else 1 - ND.cdf((line + a - m - o) / sig))) for _, g, m in use) for o in grid])
        i = int(np.argmax(ll))
        inside = grid[ll >= ll[i] - ec["lr_drop_90"]]
        out["fits"][f"{a:g}"] = {"offset_k": round(float(grid[i]), 3), "lo_k": round(float(inside.min()), 3),
                                 "hi_k": round(float(inside.max()), 3),
                                 "excludes_zero": bool(inside.min() > 0 or inside.max() < 0)}
    lo = max((line - m for _, g, m in use if g == 0), default=None)
    hi = min((line - m for _, g, m in use if g == 1), default=None)
    cross = None if lo is None or hi is None else sum(
        1 for _, g, m in use if (g == 1 and line - m < lo) or (g == 0 and line - m > hi))
    out["hard_bracket_k"] = {"lo": None if lo is None else round(lo, 3), "hi": None if hi is None else round(hi, 3),
                             "consistent": lo is not None and hi is not None and lo <= hi, "nights_crossing": cross}
    out["nights_used"] = [{"night": n, "graced": g, "krdu_min_to_s_k": round(m, 2)} for n, g, m in use]
    return out


# ----- run -------------------------------------------------------------------------------
def climatology(nights: list[str], cfg: dict) -> dict[str, float]:
    """"""
    ccfg = config.load("climo")
    h = ccfg["krdu_history"]
    tz = ccfg["night"]["tz"]
    w32 = float(config.load("kville")["threshold"]["w32"])
    L = backtest.lines_k()
    hist = []
    for w in range(h["first_winter"], h["last_winter"] + 1):
        from bb import climo
        for d, n in climo.nights(climo.load_winter(w, ccfg), ccfg).items():
            if not n["coverage"]["ok"] or not (1 <= d.month <= 3):
                continue
            wk = week_of(d, cfg)
            if wk < 0:
                continue
            ser = [(climo._t(r), r["t2m_k"]) for r in n["rows"] if r["t2m_k"] is not None]
            start = backtest.checkpoint_utc(d, cfg["window_start"], tz)
            hist.append({"winter": d.year, "week": wk, **{k: backtest.min_to(ser, start, backtest.checkpoint_utc(d, k, tz))
                                                         for k in ("01:00", "02:30")}})
    out = {}
    for n in nights:
        d = date.fromisoformat(n)
        out[n] = btscore.clim_ref(hist, d.year, week_of(d, cfg), backtest.shift_start(d), L, w32)
    return out


def run(cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    labs = labels(cfg)
    obs = observable(labs)
    want = {r["night_ET"] for r in obs}
    inp = Inputs(cfg)
    clim = climatology(sorted(want), cfg)
    res = {"replay": {}}
    for iss, key in (("16:22", "decided_by_1622"), ("21:34", "decided_by_2134")):
        res["replay"][iss] = replay(night1_shipped(inp, iss, want), labs, key, clim, cfg)
    # ranking: issuance at 16:22 on each week's first night
    first = {}
    for n in sorted(want):
        ws = week_start(date.fromisoformat(n), cfg)
        first.setdefault(ws, []).append(n)
    n1_want = {ws.isoformat() for ws in first}
    pairs = {(n, (date.fromisoformat(n) - ws).days + 1) for ws, ns in first.items() for n in ns
             if (date.fromisoformat(n) - ws).days >= 1}
    p1 = night1_shipped(inp, "16:22", n1_want)
    pl = leads_shipped(inp, pairs)
    p_week = {}
    for ws, ns in first.items():
        for n in ns:
            k = (date.fromisoformat(n) - ws).days + 1
            v = p1.get(n) if k == 1 else pl.get((n, k))
            if v is not None:
                p_week[n] = v
    res["ranking"] = ranking(p_week, labs, cfg) | {"forecasts": {n: round(v, 3) for n, v in sorted(p_week.items())}}
    res["offset"] = offset_check(cfg)
    # JC-14 condition 1 (deviation from section 12, reported beside it): without the two named
    # non-temperature graces, and without every grace whose stated reason isn't temperature
    named = set(cfg["ecall"]["offset_review_drop"])
    nt = non_temperature_nights(cfg)
    res["offset_review"] = {"named": sorted(named), "non_temperature": nt,
                            "without_named": offset_check(cfg, named),
                            "without_non_temperature": offset_check(cfg, named | set(nt))}
    return res


def report_md(r: dict) -> str:
    L = ["# Level 2.3 E_call replay, ranking skill, offset cross-check (written by `bb backtest ecall`)", "",
         "Prereg section 12. Forecasts are the shipped backtest probabilities (model B at S, A where ECMWF is missing; nights 2-7",
         "pooled), each night predicted by the fold that leaves out its winter. Labels: weather grace at the",
         "shift start (`label_weather_shift`), 47 observable nights in 2024-25 and 2025-26. Nothing gates.", "",
         "## Last two seasons, replayed", "",
         "| issuance | scored | already decided | Brier | graced | mean forecast | BSS vs climatology [90%] | BSS vs the two seasons' rate [90%] |",
         "|---|---|---|---|---|---|---|---|"]
    for iss, x in r["replay"].items():
        L.append(f"| {iss} | {x['scored']} | {x['decided']} | {x['brier']} | {x['graced_rate']} | {x['mean_p']} | "
                 f"{x['bss_clim']} [{x['bss_clim_90'][0]}, {x['bss_clim_90'][1]}] | {x['bss_rate']} [{x['bss_rate_90'][0]}, {x['bss_rate_90'][1]}] |")
    for iss, x in r["replay"].items():
        t = x["track"]
        L += ["", f"{iss}: nights we said 60% or more: {t['hi']['froze']:g} of {t['hi']['said']} graced; "
                  f"nights we said 30% or less: {t['lo']['froze']:g} of {t['lo']['said']} graced."
              + (f" Not scored (inputs missing): {', '.join(x['missing_inputs'])}." if x["missing_inputs"] else "")]
    rk = r["ranking"]
    L += ["", "## Ranking skill (top 2 nights of each week, forecast at 16:22 on the week's first night)", "",
          f"Mean over weeks of (grace rate of the top 2 - the week's rate): {rk['skill']} "
          f"[90% {rk['skill_90'][0]}, {rk['skill_90'][1]}], {rk['nights_ranked']} nights.", "",
          "| week from | observable nights | graced | top 2 | top 2 graced | counted |", "|---|---|---|---|---|---|"]
    for w in rk["weeks"]:
        L.append(f"| {w['week']} | {w['nights']} | {w['graced']} | {', '.join(w['top'])} | {w['top_graced']} | {'yes' if w['counted'] else 'no'} |")
    o = r["offset"]
    L += ["", "## Offset cross-check (R8): app minus KRDU", "",
          f"{o['nights']} nights ({o['graced']} weather-graced, {o['tented_checked']} tented with a check). "
          "A check on the zero offset only; it does not change `proxy.baseline_offset`.", "",
          "| anticipation allowance | estimate | 90% interval | excludes 0 |", "|---|---|---|---|"]
    for a, x in o["fits"].items():
        L.append(f"| {units.render_delta(float(a))} | {units.render_delta(x['offset_k'])} | "
                 f"[{units.render_delta(x['lo_k'])}, {units.render_delta(x['hi_k'])}] | {'YES' if x['excludes_zero'] else 'no'} |")
    hb = o["hard_bracket_k"]
    rd = lambda v: "n/a" if v is None else units.render_delta(v)
    rv = r.get("offset_review")
    if rv:
        L += ["", "### Re-run without non-temperature graces (JC-14 condition 1; a deviation from section 12, reported beside it)", "",
              f"Named in the review: {', '.join(rv['named'])}. Every grace whose stated reason isn't temperature: "
              f"{', '.join(rv['non_temperature'])}.", "",
              "| nights left out | nights | allowance 0 °F | allowance +1 °F | allowance +2 °F |", "|---|---|---|---|---|"]
        for label, x in (("none (as registered)", o), ("the two named", rv["without_named"]),
                         ("all non-temperature", rv["without_non_temperature"])):
            cells = [f"{units.render_delta(f['offset_k'])} [{units.render_delta(f['lo_k'])}, {units.render_delta(f['hi_k'])}]"
                     + (" excludes 0" if f["excludes_zero"] else "") for f in x["fits"].values()]
            L.append(f"| {label} | {x['nights']} | " + " | ".join(cells) + " |")
    L += ["", f"Hard interval-censored bracket: offset between {rd(hb['lo'])} and {rd(hb['hi'])} "
              f"({'consistent' if hb['consistent'] else 'empty: the nights cross'}; {hb['nights_crossing']} nights cross the bracket).", ""]
    return "\n".join(L)


def write(r: dict, cfg: dict | None = None):
    cfg = cfg or _cfg()
    d = config.ROOT / cfg["ecall"]["out_dir"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "ecall.json").write_text(json.dumps(r, indent=1, sort_keys=True, default=str) + "\n")
    (d / "report.md").write_text(report_md(r))
    return d
