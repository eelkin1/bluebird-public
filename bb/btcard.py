"""Reads the committed score files and writes `reports/backtest_card.md` in the format of the
Product Document section 19 trust ramp. Every number comes from those files; nothing is
recomputed or typed in by hand.
"""

from __future__ import annotations

import json

from bb import config, units


def _load(path: str) -> dict:
    return json.loads((config.ROOT / path).read_text())


def _pct(x: float) -> str:
    return f"{round(100 * x)}%"


def _ci(lo: float, hi: float) -> str:
    return f"{lo:.2f} to {hi:.2f}"


def _w32() -> str:
    return f"{config.load('kville')['threshold']['w32']:g}"


def _key(sc: dict, o: float) -> str:
    return next(k for k in sc["r7"] if k.startswith("KRDU, offset ") and float(k.split("offset ")[1].split(" ")[0]) == o)


def _ecmwf_untested() -> str:
    xc = config.ROOT / config.load("backtest")["ecmwf"]["xcheck_out"]
    tried = xc.exists() and json.loads(xc.read_text()).get("values_matched") == 0
    why = ("Not tested: the AWS mirror returned no 2025-26 ECMWF files (and none of the 18 cross-check "
           "nights) to the bluebird-run check run, so model B cannot be scored on all six winters. "
           if tried else "Not yet tested: the 2025-26 ECMWF winters come from the bluebird-run check run. ")
    return why + ("As pre-registered (section 7), model A ships and ECMWF stays display only (zero weight) "
                  "until it can be scored on all six winters.")


def build(cfg: dict | None = None) -> str:
    cfg = cfg or config.load("backtest")
    sc = _load(f"{cfg['score']['out_dir']}/score.json")
    ld = _load(f"{cfg['lead']['fit_dir']}/scores.json")
    ec = _load(f"{cfg['ecall']['out_dir']}/ecall.json")
    g, s = sc["cells"]["16:22|s"], sc["shipped"]["16:22|s"]
    t = g["track"]
    met = g["pass"]["bar"] and s["pass"]["bar"]
    lim = cfg["score"]["cal_large_max"]
    L = ["# K-ville backtest card (level 2.3)", "",
         "Written by `bb backtest card` from `data/backtest/score/score.json`, "
         "`data/backtest/lead/fit/scores.json` and `data/backtest/ecall/ecall.json`.", "",
         "**What this scores.** Forecasts of the airport (KRDU) reading, made with only what was available at "
         "the time, on every night from 8 Jan to 18 Feb in 2021-2026, each winter predicted by a model fitted "
         "on the other five. The app's offset from the airport is not in this test: it is measured only by the "
         "December dry run and the season's logger.", "",
         "## Tonight's odds (4:22 pm, by your shift start)", "",
         f"**Backtest bar: {'PASS' if met else 'FAIL'}.** The gate is the calibrated model: skill against the "
         f"normal rate for that week {g['bss']:.2f} (90% range {_ci(g['bss_lo'], g['bss_hi'])}; the bar needs the "
         f"range above 0, the target is 0.10), and average forecast minus nights that froze "
         f"{100 * g['cal_large']:+.1f} points (limit: {round(100 * lim)} points either way). What ships adds the "
         f"spread for the app's unknown offset: {s['bss']:.2f} ({_ci(s['bss_lo'], s['bss_hi'])}), "
         f"{100 * s['cal_large']:+.1f} points, {'also passing' if s['pass']['bar'] else 'NOT passing'}. "
         f"{g['nights']} nights.", "",
         f"- Nights we said 60% or more: froze about {round(t['hi']['froze'])} of {t['hi']['said']}.",
         f"- Nights we said 30% or less: froze about {round(t['lo']['froze'])} of {t['lo']['said']}.",
         "- (\"Froze\" is the scored label: a night whose lowest airport reading was 31 °F or lower counts 1, "
         f"one whose lowest was 32 °F counts {_w32()}, so these counts are sums: {t['hi']['froze']:g} and "
         f"{t['lo']['froze']:g}.)", ""]
    rp = ec["replay"]["16:22"]
    tr = rp["track"]
    L += ["**Last two seasons, replayed** (real grace calls, 2024-25 and 2025-26; "
          f"{rp['scored']} nights not yet announced at 4:22 pm):", "",
          f"- Nights we said 60% or more: graced {tr['hi']['froze']:g} of {tr['hi']['said']}.",
          f"- Nights we said 30% or less: graced {tr['lo']['froze']:g} of {tr['lo']['said']}.", "",
          "## If the app reads differently from the airport", "",
          "| if the app reads | skill (90% range), what ships | average forecast minus nights that froze: model / what ships | bar: model / what ships |",
          "|---|---|---|---|"]
    names = {"KRDU, offset 0 (primary)": "the same as the airport", "RTMA at 27708": "like RTMA at Duke"}

    def off(k):
        return float(k.split("offset ")[1].split(" ")[0])
    order = [k for k in names if k in sc["r7"]] + sorted((k for k in sc["r7"] if k not in names), key=off, reverse=True)
    for k in order:
        row = sc["r7"][k]
        m, sh = row["model"], row["shipped"]
        label = names.get(k) or k.replace("KRDU, offset ", "").replace(" °F", " °F vs the airport")
        L.append(f"| {label} | {sh['bss']:.2f} ({_ci(sh['bss_lo'], sh['bss_hi'])}) | "
                 f"{100 * m['cal_large']:+.1f} / {100 * sh['cal_large']:+.1f} points | "
                 f"{'pass' if m['pass'] else 'FAIL'} / {'pass' if sh['pass'] else 'FAIL'} |")
    offs = sorted((off(k), sc["r7"][k]) for k in sc["r7"] if k not in names)
    fail_m = [o for o, r in offs if not r["model"]["pass"]]
    fail_s = [o for o, r in offs if not r["shipped"]["pass"]]
    ok_m = [o for o, r in offs if r["model"]["pass"]]
    L.append("")
    if not fail_m and not fail_s:
        L.append("The bar holds at every offset tested.")
    else:
        worst = offs[0]
        first = max(fail_m or fail_s)
        o0 = ec["offset"]["fits"]["0"]
        rv = ec.get("offset_review", {}).get("without_named", {}).get("fits", {})
        ests = [o0["offset_k"]] + [rv[a]["offset_k"] for a in ("0", "0.556") if a in rv]
        L.append(f"**The bar's calibration fails if the app reads {-first:.1f} °F or more below the airport** (it "
                 f"passes at {-min(ok_m):.1f} °F below). There the calibrated model's odds run "
                 f"{-100 * sc['r7'][_key(sc, first)]['model']['cal_large']:.0f} points too low, and at "
                 f"{-worst[0]:.1f} °F below, {-100 * worst[1]['model']['cal_large']:.0f} points too low"
                 f"{' (what ships fails there too)' if worst[0] in fail_s else ''}. The labelled-night cross-check "
                 f"below puts the app between {units.render_delta(max(ests))} and {units.render_delta(min(ests))} "
                 "from the airport, depending on which nights count, which reaches that range. If the offset really "
                 f"is that cold, the odds would read about {round(100 * lim)} points or more too low until the "
                 "December dry run measures the offset and corrects it.")
    L.append("")
    r8 = cfg["score"].get("r8_offsets_f", [])
    if r8:
        o0 = ec["offset"]["fits"]["0"]
        rv0 = ec.get("offset_review", {}).get("without_named", {}).get("fits", {}).get("0")
        want = sorted({round(1.8 * x, 1) for x in [o0["offset_k"], o0["lo_k"]] + ([rv0["offset_k"]] if rv0 else [])})
        if sorted(round(x, 1) for x in r8) != want:
            L += [f"**Warning:** `score.r8_offsets_f` {r8} no longer matches the cross-check ({want}); re-run the score.", ""]
    L += ["## Nights 2-7 (shift start)", "", "| days ahead | skill (90% range) | swaps allowed |", "|---|---|---|"]
    cell = ld["cells"]["s"]
    for d, x in cell["shipped_per_lead"].items():
        L.append(f"| {d} | {x['bss']:.2f} ({_ci(x['bss_lo'], x['bss_hi'])}) | {'yes' if x['interval_excludes_0'] else 'no'} |")
    rk = ec["ranking"]
    L += ["", f"Weekly ranking (real grace calls): the two nights ranked highest each week were graced "
              f"{round(100 * rk['skill'])} points more often than that week's average "
              f"(90% range {round(100 * rk['skill_90'][0])} to {round(100 * rk['skill_90'][1])}; "
              f"{sum(w['counted'] for w in rk['weeks'])} weeks from two cold seasons).", ""]
    er = sc.get("ecmwf_rule")
    L += ["## ECMWF", "",
          (f"Tested on all six winters: Brier A {er['brier_a']}, with ECMWF {er['brier_b']}; better in "
           f"{er['b_wins']} of 6 winters. " + ("ECMWF joins the odds." if er["b_ships"] else
                                               "ECMWF stays display only (zero weight)."))
          if er else _ecmwf_untested(), ""]
    o = ec["offset"]["fits"]["0"]
    rv = ec.get("offset_review", {}).get("without_named", {}).get("fits", {})
    L += ["## Offset cross-check from the labelled nights", "",
          f"As registered: the app reads {units.render_delta(o['offset_k'])} vs the airport "
          f"(90% range {units.render_delta(o['lo_k'])} to {units.render_delta(o['hi_k'])})."
          + (f" Without the storm and ice graces: {units.render_delta(rv['0']['offset_k'])} "
             f"({units.render_delta(rv['0']['lo_k'])} to {units.render_delta(rv['0']['hi_k'])}); with a 1 °F "
             f"allowance for early calls, {units.render_delta(rv['0.556']['offset_k'])} "
             f"({units.render_delta(rv['0.556']['lo_k'])} to {units.render_delta(rv['0.556']['hi_k'])})." if rv else "")
          + " You kept the zero offset; the dry run decides at the freeze (JC-13, JC-14).", "",
          "## What the build decided that the documents didn't", "",
          "Class A calls in `ops/judgment_calls.md`: JC-3 (truth: KRDU, zero offset), JC-4 (GEPS display only), "
          "JC-5 (9:34 pm reuses the 4:22 pm ensembles), JC-6/JC-7 (night 1 uses the fitted model), JC-8/JC-9 "
          "(nights 2-7 shared lead-aware model), JC-10 (NBM overnight-low input moved by percentiles), "
          "JC-11/JC-12 (shared model kept for night 2), JC-13/JC-14 (zero offset kept). "
          "Errata 44-51 in `docs/errata.md`. Report deviations: `data/backtest/score/report.md`.", ""]
    return "\n".join(L)


def write(cfg: dict | None = None):
    p = config.ROOT / "reports" / "backtest_card.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(build(cfg))
    return p
