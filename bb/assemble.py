"""`bb assemble`: accepted moves applied to every member, inside the caps (level 3.2).

Product Document section 7 ("Assemble in code", "Moves and caps", novel moves, "No override by
agreement"); Agent Manual memo rules (magnitude in the agent's units: °F for degF_shift,
positive warmer; hours for hours_shift, positive later; a likelihood ratio for
scenario_reweight; a factor for spread_change) and Chief tab steps 9-11. Caps and rules come
from `config/mechanisms.yaml` (JC-41). No interpolation in time anywhere (CLAUDE.md).

    bb assemble --case <id> --run RUN

reads question.json and, in the run folder, baseline_inputs.json, accept.json and (optional)
scenarios.json; writes assembled.json once; prints it. Exit 0, or 1 when refused.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import replace
from datetime import timedelta
from statistics import NormalDist

from bb import baseline as bl
from bb import case as bbcase
from bb import confidence as bbconf
from bb import config, events, timing
from bb.output import atomic_write

FORMS = {"degF_shift", "hours_shift", "scenario_reweight", "spread_change"}
P_CLIP = 0.005           # log-odds of a share of exactly 0 or 1 is infinite; clip first (JC-45)
AMOUNT_KINDS = {"snow_total", "precip_total", "ice_total", "gust_max", "wind_max", "thunder"}
TEMP_KINDS = {"temp_min", "temp_max"}
TEMP_FORMS = {"degF_shift", "hours_shift"}
BUILTIN_SCENARIOS = {"S-under": -1.0, "S-over": 1.0}


def builtin_shift(moves: list[dict]) -> float:
    """Log-odds change from reweighting moves on S-under / S-over: a ratio L on S-over multiplies the
    event's odds by L; on S-under it divides them by L (P(E|S) is 0 under and 1 over by construction)."""
    return sum(BUILTIN_SCENARIOS[m["target"]] * math.log(m["ratio"]) for m in moves
               if "ratio" in m and m.get("target") in BUILTIN_SCENARIOS)


class MoveError(ValueError):
    pass


def _mcfg() -> dict:
    return config.load("mechanisms")


def logit(p: float) -> float:
    p = min(max(p, P_CLIP), 1 - P_CLIP)
    return math.log(p / (1 - p))


def expit(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def _clip(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


# ---- checking and capping one move --------------------------------------------------------------

def _novel_row(mcfg: dict) -> dict:
    """Caps a novel move uses: the provisional ones (±1.5 °F, the default hours cap)."""
    caps = [r["cap_k"] for r in mcfg["mechanisms"].values() if r["status"] == "provisional"]
    return {"status": "novel", "forms": sorted(FORMS), "cap_k": min(caps)}


def check_move(m: dict, mcfg: dict | None = None) -> dict:
    """Registry checks and the per-move cap. Returns the move with `status` and, for moves that
    will be applied, the capped SI amount (`delta_k`, `shift_s`, `factor` or `ratio`) and
    `capped`. Novel moves get status `novel` here; the 0.2 rule runs in `assemble_event`."""
    mcfg = mcfg or _mcfg()
    rules = mcfg["rules"]
    code, form = m["mechanism_code"], m["form"]
    out = dict(m)
    if not m.get("accepted"):
        return out | {"status": "rejected"}
    if code.startswith(rules["novel_prefix"]):
        if m.get("rebutted") and not m.get("reason"):
            return out | {"status": "refused", "why": "novel move rebutted by the Red Team and "
                          "not accepted in writing"}
        if not m.get("check"):
            return out | {"status": "refused", "why": "novel move names nothing code can check"}
        row, status = _novel_row(mcfg), "novel"
    else:
        row = mcfg["mechanisms"].get(code)
        if row is None:
            raise MoveError(f"{code} is not registered and is not NEW_*")
        if row.get("active", True) is False or row["status"] == "evidence_only":
            raise MoveError(f"{code} is not an active move ({row['status']})")
        if row["status"] == "code_only" and m.get("seat") != "code":
            raise MoveError(f"{code} is applied by code only, never proposed by a seat")
        if form not in row["forms"]:
            raise MoveError(f"{code} does not take the form {form} (allowed: {row['forms']})")
        status = "applied"
    if form == "hours_shift" and not mcfg["rules"].get("hours_moves_enabled", False):
        return out | {"status": "refused", "why": "hours moves wait for the feature-timing method "
                      "(R2 review of 3.2, JC-45); argue the timing as a °F move"}
    if form == "hours_shift" and not row.get("timing"):
        return out | {"status": "refused", "why": f"{code} names no timing feature in config "
                      "(bb/timing.py); argue the timing as a °F move"}
    mag = float(m["magnitude"])
    if form == "degF_shift":
        want, cap = mag * 5.0 / 9.0, float(row["cap_k"])
        got = _clip(want, -cap, cap)
        return out | {"status": status, "delta_k": got, "capped": abs(got - want) > 1e-12}
    if form == "hours_shift":
        want = mag * 3600.0
        cap = float(row.get("hours_cap_s", rules["default_hours_cap_s"]))
        got = _clip(want, -cap, cap)
        return out | {"status": status, "shift_s": got, "capped": abs(got - want) > 1e-12,
                      "effect_cap_k": float(row["cap_k"]), "feature": row["timing"]["feature"],
                      "slope_thr": float(rules["timing_min_slope_change_k_per_s"])}
    if form == "spread_change":
        if mag <= 0:
            raise MoveError(f"{code}: a spread factor must be positive")
        got = _clip(mag, float(rules["spread_factor_min"]), float(rules["spread_factor_max"]))
        return out | {"status": status, "factor": got, "capped": abs(got - mag) > 1e-12,
                      "effect_cap_k": float(row["cap_k"])}
    if mag <= 0:
        raise MoveError(f"{code}: a likelihood ratio must be positive")
    lr = float(rules["reweight_lr_per_mechanism"])
    got = _clip(mag, 1 / lr, lr)
    return out | {"status": status, "ratio": got, "capped": abs(got - mag) > 1e-12}


def cap_ratios(moves: list[dict], mcfg: dict | None = None) -> None:
    """Per mechanism the product of ratios within [1/2, 2]; all together within [1/3, 3].
    Scales log-ratios back in place, so each move keeps its direction and relative size."""
    mcfg = mcfg or _mcfg()
    per, tot = float(mcfg["rules"]["reweight_lr_per_mechanism"]), float(mcfg["rules"]["reweight_lr_total"])
    rw = [m for m in moves if "ratio" in m]
    for code in {m["mechanism_code"] for m in rw}:
        group = [m for m in rw if m["mechanism_code"] == code]
        s = sum(math.log(m["ratio"]) for m in group)
        if abs(s) > math.log(per) + 1e-12:
            k = math.log(per) / abs(s)
            for m in group:
                m["ratio"], m["capped"] = math.exp(math.log(m["ratio"]) * k), True
    s = sum(math.log(m["ratio"]) for m in rw)
    if abs(s) > math.log(tot) + 1e-12:
        k = math.log(tot) / abs(s)
        for m in rw:
            m["ratio"], m["capped"] = math.exp(math.log(m["ratio"]) * k), True


def _scaled(m: dict, t: float) -> dict:
    """The move with its capped amount scaled by t in [0, 1] (log scale for ratios and factors)."""
    o = dict(m)
    if "delta_k" in o:
        o["delta_k"] = m["delta_k"] * t
    if "shift_s" in o:
        o["shift_s"] = m["shift_s"] * t
    if "factor" in o:
        o["factor"] = math.exp(math.log(m["factor"]) * t)
    if "ratio" in o:
        o["ratio"] = math.exp(math.log(m["ratio"]) * t)
    return o


def cap_sums(moves: list[dict], mcfg: dict | None = None) -> None:
    """Moves of one mechanism on one event can't add up past that mechanism's cap"""
    mcfg = mcfg or _mcfg()
    for key in ("delta_k", "shift_s"):
        groups: dict[str, list[dict]] = {}
        for m in moves:
            if key in m:
                groups.setdefault(m["mechanism_code"], []).append(m)
        for code, group in groups.items():
            row = mcfg["mechanisms"].get(code) or _novel_row(mcfg)
            cap = float(row["cap_k"]) if key == "delta_k" else float(
                row.get("hours_cap_s", mcfg["rules"]["default_hours_cap_s"]))
            tot = sum(m[key] for m in group)
            if abs(tot) > cap + 1e-12:
                k = cap / abs(tot)
                for m in group:
                    m[key], m["capped"] = m[key] * k, True


def scale_novel(m: dict, ev_json, paths, nbm_entry, scen, cfg, p0: float, lim: float, wpc_entry=None,
                wn3_entry=None, snow_entry=None, history_entry=None, family_entries=None) -> None:
    """Cut a novel move back until its effect alone is the novel limit (bisection on its size)."""
    lo, hi = 0.0, 1.0
    for _ in range(50):
        mid = (lo + hi) / 2
        p = event_probability(ev_json, paths, nbm_entry, [_scaled(m, mid)], scen, cfg, wpc_entry, wn3_entry, snow_entry, history_entry,
                              family_entries=family_entries)["p"]
        if abs(logit(p) - logit(p0)) > lim:
            hi = mid
        else:
            lo = mid
    sm = _scaled(m, lo)
    for k in ("delta_k", "shift_s", "factor", "ratio"):
        if k in sm:
            m[k] = sm[k]
    p = event_probability(ev_json, paths, nbm_entry, [m], scen, cfg, wpc_entry, wn3_entry, snow_entry, history_entry,
                              family_entries=family_entries)["p"]
    m.update(capped=True, novel_scale=lo, p_alone=p, logodds_alone=logit(p) - logit(p0))


# ---- members -----------------------------------------------------------------------------------

WN3_KEY = "wn3:vote"


def member_weights(paths, ev, cfg=None, wn3: bool = False) -> dict[str, float]:
    """Each member's share of the vote: centres get equal votes (ECMWF family capped at half,
    as bb.baseline.p_raw), split equally among that centre's members with a value. wn3=True adds
    the WeatherNext 3 vote as one pseudo-member of its own centre (JC-82)."""
    cfg = cfg or bl._cfg()
    allowed = set(cfg["member_sources"][ev.kind])
    by_c: dict[str, list[str]] = {}
    for p in paths:
        if p.source in allowed and events.member_value(p, ev) is not None:
            by_c.setdefault(cfg["centres"][p.source], []).append(f"{p.source}:{p.member}")
    if not by_c:
        return {}
    raw = bl.p_raw([{"centre": c, "hit": True} for c, ms in by_c.items() for _ in ms], cfg,
                   {"wn3": 0.0} if wn3 else None)
    out = {mid: raw["centres"][c]["weight"] / len(ms) for c, ms in by_c.items() for mid in ms}
    if wn3:
        out[WN3_KEY] = raw["centres"]["wn3"]["weight"]
    return out


def shifted_value(path: events.MemberPath, ev: events.Event, moves: list[dict]) -> float | None:
    """The member's event statistic after the °F and hours moves for this event."""
    base = events.member_value(path, ev)
    if base is None:
        return None
    v = base
    for m in moves:
        if "shift_s" not in m:
            continue
        # feature-anchored (bb/timing.py, JC-49): only the argued feature moves
        d = timing.member_change(path, ev, m["feature"], m["shift_s"], m["slope_thr"])
        if d is None:
            continue
        cap = m["effect_cap_k"]
        v += _clip(d, -cap, cap)
    v += sum(m.get("delta_k", 0.0) for m in moves)
    return v


def _wmedian(vals: dict[str, float], w: dict[str, float]) -> float:
    items = sorted(vals.items(), key=lambda kv: kv[1])
    tot, acc = sum(w[k] for k, _ in items), 0.0
    for k, v in items:
        acc += w[k]
        if acc >= tot / 2:
            return v
    return items[-1][1]


def member_values(paths, ev, moves, cfg=None) -> dict[str, float]:
    cfg = cfg or bl._cfg()
    allowed = set(cfg["member_sources"][ev.kind])
    vals = {}
    for p in paths:
        if p.source in allowed:
            v = shifted_value(p, ev, moves)
            if v is not None:
                vals[f"{p.source}:{p.member}"] = v
    spread = [m for m in moves if "factor" in m]
    if spread and vals:
        w = member_weights(paths, ev, cfg)
        med = _wmedian(vals, w)
        f = math.prod(m["factor"] for m in spread)
        new = {k: med + f * (v - med) for k, v in vals.items()}
        if ev.kind in TEMP_KINDS:
            # every form answers to the mechanism's °F cap (JC-41): clip each member's change
            cap = min(m["effect_cap_k"] for m in spread)
            new = {k: vals[k] + _clip(new[k] - vals[k], -cap, cap) for k in vals}
        if ev.kind in AMOUNT_KINDS:
            new = {k: max(v, 0.0) for k, v in new.items()}
        vals = new
    return vals


def share(vals: dict[str, float], w: dict[str, float], ev, members: list[str] | None = None):
    """Weighted share of members that hit; the WN3 vote (WN3_KEY) holds a chance, not a value."""
    keys = [k for k in (members if members is not None else vals) if k in vals and k in w]
    tot = sum(w[k] for k in keys)
    if tot <= 0:
        return None
    return sum(w[k] * (vals[k] if k == WN3_KEY else float(ev.hit(vals[k]))) for k in keys) / tot


# ---- NBM ---------------------------------------------------------------------------------------

def nbm_moved(entry, ev, delta_k: float, factor: float, cfg=None) -> float | None:
    if not entry or set(entry) == {"day"}:    # nothing, or only the day's own input riding along
        return None
    if ev.kind == "thunder":                  # a ready chance, no percentiles to move (step 4 W1)
        return bl.p_nbm(entry, ev, cfg)[0]
    pc = {k: float(v) for k, v in entry["pcts"].items() if v is not None}
    if factor != 1.0 and pc:
        mid = pc.get("50", pc.get(50))
        if mid is None:
            mid = sorted(pc.values())[len(pc) // 2]
        pc = {k: mid + factor * (v - mid) for k, v in pc.items()}
        if ev.kind in AMOUNT_KINDS:
            pc = {k: max(v, 0.0) for k, v in pc.items()}
    return bl.p_nbm(dict(entry, pcts=pc), replace(ev, threshold=ev.threshold - delta_k), cfg)[0]


# ---- scenarios ---------------------------------------------------------------------------------

def scenario_table(scen: list[dict] | None, vals, w, ev, ratios: list[dict]) -> list[dict] | None:
    """Named scenarios: vote-weighted share, P(E|S), and the share after reweighting."""
    if not scen:
        return None
    rows = []
    for s in scen:
        mem = [k for k in s["members"] if k in w and k in vals]
        sh = sum(w[k] for k in mem)
        rows.append({"id": s["id"], "share": sh, "p_e": share(vals, w, ev, mem)})
    tot = sum(r["share"] for r in rows)
    if tot <= 0:
        return None
    for r in rows:
        r["share"] /= tot
        lr = math.prod(m["ratio"] for m in ratios if m.get("target") == r["id"])
        r["moved"] = r["share"] * lr
    tot2 = sum(r["moved"] for r in rows)
    for r in rows:
        r["moved"] /= tot2
    return rows


def coherence(rows: list[dict] | None, p_team: float, mcfg: dict) -> dict | None:
    """S-other fixed; the named scenarios' shares tilted until Σ P(S)·P(E|S) is within tolerance."""
    if not rows:
        return None
    so, tol = float(mcfg["rules"]["s_other_share"]), float(mcfg["rules"]["coherence_points"])
    named = [r for r in rows if r["p_e"] is not None]

    def total(lam):
        ws = [r["moved"] * math.exp(lam * r["p_e"]) for r in named]
        z = sum(ws)
        return (1 - so) * sum(wi / z * r["p_e"] for wi, r in zip(ws, named)) + so * p_team, \
            [wi / z for wi in ws]

    before, shares = total(0.0)
    out = {"s_other": so, "sum_before": before, "rescaled": False}
    if abs(before - p_team) <= tol:
        out["shares"] = {r["id"]: (1 - so) * s for r, s in zip(named, shares)}
        return out
    lo, hi = -60.0, 60.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if total(mid)[0] < p_team:
            lo = mid
        else:
            hi = mid
    after, shares = total((lo + hi) / 2)
    out.update(rescaled=True, sum_after=after, coherent=abs(after - p_team) <= tol,
               shares={r["id"]: (1 - so) * s for r, s in zip(named, shares)})
    return out


# ---- one event ---------------------------------------------------------------------------------

def event_probability(ev_json, paths, nbm_entry, moves, scen=None, cfg=None, wpc_entry=None, wn3_entry=None,
                      snow_entry=None, history_entry=None, nbm_day_entry=None, family_entries=None) -> dict:
    """p for one event with the given moves (already checked and capped), before the backstop.

    Snow and ice with a WPC p_base (JC-53): WPC can't be moved, so the members' change from a
    direct move is added to p_base's log-odds, like hours moves (JC-55)."""
    cfg = cfg or bl._cfg()
    ev = events.parse(ev_json, cfg)
    base = bl.event_baseline(ev_json, paths, nbm_entry, cfg, wpc_entry, wn3_entry, snow_entry, history_entry,
                             nbm_day_entry, family_entries)
    p0 = base["p_base"]
    if p0 is None:
        return {"event": ev.id, "p_base": None, "p": None}
    whole, t_rest = ev, None
    if base["basis"] == "members+history":    # moves act on the days the members reach (JC-FX-9)
        ev, t_rest = bl.split_temp(ev, snow_entry)
    mv = [m for m in moves if m["event"] == ev.id and m.get("status") in ("applied", "novel")]
    vote = base.get("p_wn3_vote") is not None
    w = member_weights(paths, ev, cfg, wn3=vote)
    direct = [m for m in mv if "delta_k" in m or "factor" in m]
    vals_d = member_values(paths, ev, direct, cfg)
    vals_a = member_values(paths, ev, [m for m in mv if "ratio" not in m], cfg)
    dk = sum(m.get("delta_k", 0.0) for m in direct)
    f = math.prod(m["factor"] for m in direct if "factor" in m)
    if vote:                                  # the WN3 vote moves with direct °F moves (JC-82)
        vals_d[WN3_KEY] = vals_a[WN3_KEY] = bl.wn3_vote_p(wn3_entry, ev, cfg, dk)
    pm_d = share(vals_d, w, ev) if w else None
    pn = nbm_moved(nbm_entry, ev, dk, f, cfg)
    halves = [x for x in (pm_d, pn) if x is not None]
    if base["basis"] == "fitted_blend":       # level 4.4a (JC-161): a direct move shifts F's Gaussian
        fb = base["fitted_blend"]

        def pf(mu, sig):
            F = NormalDist(mu, max(sig, 1e-6)).cdf(fb.get("line_k", ev.threshold))
            return F if ev.op in ("<", "<=") else 1 - F
        p = expit(logit(p0) + logit(pf(fb["mu_k"] + dk, fb["sigma_k"] * f)) - logit(pf(fb["mu_k"], fb["sigma_k"])))
    elif base["basis"] in ("wpc", "nbm+wpc"):
        pm0 = share(member_values(paths, ev, [], cfg), w, ev) if w else None
        p = p0 if pm0 is None or pm_d is None else expit(logit(p0) + logit(pm_d) - logit(pm0))
    elif base["basis"] in ("history", "engine"):
        p = p0                                # JC-86: moves act on it through the log-odds steps below
    elif base["basis"].startswith(("snow_members", "precip_members", "gust_families")):
        p = p0
        if "+nbm" in base["basis"] and pn is not None:
            from bb import snowstart
            if base["basis"].startswith("gust_families"):
                ens = snowstart.ensemble_mean((base.get("snow_blend") or {}).get("votes") or {})
            else:
                ens = base.get("p_snow_members")
            shorts = [pn] + ([base["p_wpc"]] if "+wpc" in base["basis"] and base.get("p_wpc") is not None else [])
            if ens is not None:
                p = snowstart.combine({"ensembles": ens}, sum(shorts) / len(shorts))[0]
    elif base["basis"] == "members+nbm" and pm_d is not None and pn is not None:
        p = 0.5 * pm_d + 0.5 * pn
    elif t_rest is not None and pm_d is not None:
        p = bl.join(whole, pm_d, t_rest)
    elif halves:
        p = halves[0] if base["basis"] != "nbm" or pn is None else pn
    else:
        p = p0
    if ev.kind in AMOUNT_KINDS and builtin_shift(mv):
        p = expit(logit(p) + builtin_shift(mv))               # S-under / S-over reweighting (JC-F19)
    ratios = [m for m in mv if "ratio" in m and m.get("target") not in BUILTIN_SCENARIOS]
    rows = scenario_table(scen, vals_a, w, ev, ratios)
    pm_a = share(vals_a, w, ev) if w else None
    if pm_d is not None and pm_a is not None:
        p = expit(logit(p) + logit(pm_a) - logit(pm_d))       # hours moves
    if rows and ratios:
        before = sum(r["share"] * r["p_e"] for r in rows if r["p_e"] is not None)
        after = sum(r["moved"] * r["p_e"] for r in rows if r["p_e"] is not None)
        p = expit(logit(p) + logit(after) - logit(before))    # reweighting
    return {"event": ev.id, "p_base": p0, "p": p, "scenarios": rows, "p_members": pm_a,
            "p_nbm": pn, "label": base.get("label", bl.LABEL),
            "logodds_change": logit(p) - logit(p0)}


def assemble_event(ev_json, paths, nbm_entry, moves, scen=None, cfg=None, mcfg=None, wpc_entry=None,
                   wn3_entry=None, snow_entry=None, history_entry=None, nbm_day_entry=None,
                   family_entries=None) -> dict:
    cfg, mcfg = cfg or bl._cfg(), mcfg or _mcfg()
    rules = mcfg["rules"]
    eid = ev_json["id"]
    mine = [dict(m) for m in moves if m["event"] == eid]
    kind = None
    try:
        kind = events.parse(ev_json, cfg).kind
    except events.EventError as e:
        for m in mine:
            if m.get("status") in ("novel", "applied"):
                m["status"], m["why"] = "refused", f"{eid} has no number to move ({e})"
        return {"event": eid, "p_base": None, "label": bl.LABEL, "moves": mine, "p_team": None,
                "gaps": [f"no baseline for this event: {e}"]}
    for m in mine:
        if m.get("status") in ("novel", "applied") and m["form"] in TEMP_FORMS and kind not in TEMP_KINDS:
            m["status"], m["why"] = "refused", f"{m['form']} acts on temperature; {eid} is {kind}"
        if m.get("status") in ("novel", "applied") and m["form"] == "spread_change" and kind == "thunder":
            m["status"], m["why"] = "refused", (f"{eid} is a storm chance with no spread to change; use scenario_reweight "
                                                "on S-over (storms likelier) or S-under (less likely)")
    cap_sums([m for m in mine if m.get("status") in ("novel", "applied")], mcfg)
    for m in mine:
        if m.get("status") in ("novel", "applied") and m["form"] == "scenario_reweight" and not scen:
            if m.get("target") in BUILTIN_SCENARIOS and kind in AMOUNT_KINDS:
                continue
            m["status"], m["why"] = "refused", ("no scenarios.json: reweighting has nothing to act on"
                                                + ("; on an amount event, target S-under or S-over"
                                                   if kind in AMOUNT_KINDS else ""))
    cap_ratios([m for m in mine if m.get("status") in ("novel", "applied")], mcfg)
    base = event_probability(ev_json, paths, nbm_entry, [], scen, cfg, wpc_entry, wn3_entry, snow_entry, history_entry,
                             nbm_day_entry, family_entries)
    p0 = base["p_base"]
    out = {"event": eid, "p_base": p0, "label": base.get("label", bl.LABEL), "moves": mine}   # per event (JC-140)
    if p0 is None:
        return out | {"p_team": None, "gaps": ["no baseline for this event"]}
    for m in mine:
        if m.get("status") in ("novel", "applied") and "shift_s" in m:
            ev = events.parse(ev_json, cfg)
            allowed = set(cfg["member_sources"][ev.kind])
            used = [p for p in paths if p.source in allowed and events.member_value(p, ev) is not None]
            reach = timedelta(seconds=abs(m["shift_s"]))
            m["members_with_feature"] = sum(
                timing.find_feature(p, m["feature"], ev.start - reach, ev.end + reach,
                                    m["slope_thr"]) is not None for p in used)
            m["members_read"] = len(used)
    for m in mine:
        if m.get("status") in ("novel", "applied"):
            alone = event_probability(ev_json, paths, nbm_entry, [m], scen, cfg, wpc_entry, wn3_entry, snow_entry, history_entry,
                              family_entries=family_entries)["p"]
            m["p_alone"], m["logodds_alone"] = alone, logit(alone) - logit(p0)
            lim = float(rules["novel_cap_logodds"])
            if m["status"] == "novel" and abs(m["logodds_alone"]) > lim + 1e-12:
                m["logodds_before_cut"] = m["logodds_alone"]
                scale_novel(m, ev_json, paths, nbm_entry, scen, cfg, p0, lim, wpc_entry, wn3_entry, snow_entry, history_entry,
                            family_entries)
    live = [m for m in mine if m.get("status") in ("novel", "applied")]
    full = event_probability(ev_json, paths, nbm_entry, live, scen, cfg, wpc_entry, wn3_entry, snow_entry, history_entry,
                            family_entries=family_entries)
    reg = event_probability(ev_json, paths, nbm_entry,
                            [m for m in live if m["status"] == "applied"], scen, cfg, wpc_entry, wn3_entry, snow_entry, history_entry,
                            family_entries=family_entries)

    def backstop(d: float) -> tuple[float, float]:
        cap = float(rules["backstop_logodds_uncalibrated"] if out.get("label") == "uncalibrated"
                    and rules.get("backstop_logodds_uncalibrated") is not None else rules["backstop_logodds"])
        if own := rules.get("backstop_by_kind"):                # a kind of weather's own limit; "by engine": only where the trained code made the number
            day, kind = nbm_day_entry or (nbm_entry or {}).get("day") or {}, events.classify(ev_json, cfg)
            cap = float(own.get(f"{kind} by engine" if by_engine(day) else kind, own.get(kind, cap)))
        return (d, 1.0) if abs(d) <= cap else (math.copysign(cap, d), cap / abs(d))

    d, k = backstop(full["logodds_change"])
    d_reg, _ = backstop(reg["logodds_change"])
    p_team = expit(logit(p0) + d) if live else p0
    flat = float(rules["backstop_logodds"])
    d_flat = max(-flat, min(flat, full["logodds_change"]))
    for m in live:
        m["logodds_scaled"] = m["logodds_alone"] * k
    coh = coherence(full.get("scenarios"), p_team, mcfg)
    return out | {"p_before_backstop": full["p"] if live else p0, "backstop_scale": k, "backstop_hit": k < 1.0,
                  "p_team_flat_limit": expit(logit(p0) + d_flat) if live else p0, "flat_limit_logodds": flat,
                  "p_team": p_team, "logodds_change": d,
                  "p_team_without_novel": expit(logit(p0) + d_reg) if live else p0,
                  "scenarios": full.get("scenarios"), "coherence": coh}


def by_engine(day: dict | None) -> bool:
    """Did the trained code (bb.engine) make this event's number? For rain, its chance is there. For a high or low, it made
    every day of the window: the coldest day decides a low, and it may be the one the code didn't make (JC-NJ-2)."""
    days = ((day or {}).get("town") or {}).get("days") or []
    return ((day or {}).get("engine") or {}).get("p") is not None or (bool(days) and all(x.get("engine") == "used" for x in days))


CLOSED = "trained code makes this number, and forecasters' changes to numbers like it added nothing when tested"


def closed(q: dict, inputs: dict, mcfg: dict | None = None) -> dict[str, str]:
    """{event: why} for the numbers no forecaster may change: a limit of zero in `backstop_by_kind`. They are refused up front, so that
    nobody is asked about a change that can't count and the briefing never says one was "held back"."""
    own = (mcfg or _mcfg())["rules"].get("backstop_by_kind") or {}
    out = {}
    for e in q.get("events", []) if own else []:
        try:
            kind = events.classify(e)
        except (events.EventError, KeyError):
            continue
        coded = by_engine((inputs.get("nbm_day") or {}).get(e["id"]) or ((inputs.get("nbm") or {}).get(e["id"]) or {}).get("day"))
        lim = own.get(f"{kind} by engine", own.get(kind)) if coded else own.get(kind)
        if lim is not None and float(lim) == 0:
            out[e["id"]] = CLOSED if coded else "no change to this kind of number is taken"
    return out


def closed_in(rdir, q: dict | None = None) -> dict[str, str]:
    """`closed` for a run on disk; {} when it can't be read (the limit itself still holds in `assemble_event`)."""
    try:
        return closed(q or json.loads((rdir.parents[1] / "question.json").read_text()), run_inputs(rdir))
    except (OSError, ValueError, KeyError):
        return {}


def event_confidence(e: dict, paths, src: list, cfg: dict, asked_utc: str) -> dict:
    """JC-92: confidence in code (bb/confidence.py); dp/dK from the baseline moved 1 K each way."""
    nbm_e, wpc_e, wn3_e, snow_e, hist_e = src[:5]
    fam_e = src[5] if len(src) > 5 else None
    base = bl.event_baseline(e, paths, nbm_e, cfg, wpc_e, wn3_e, snow_e, hist_e, None, fam_e)
    dp_dk = None
    if base.get("kind") in TEMP_KINDS and base.get("p_base") is not None:
        ps = [event_probability(e, paths, nbm_e, [{"event": e["id"], "status": "applied", "delta_k": d}],
                                None, cfg, wpc_e, wn3_e, snow_e, hist_e, family_entries=fam_e)["p"]
              for d in (1.0, -1.0)]
        if None not in ps:
            dp_dk = (ps[0] - ps[1]) / 2
    return bbconf.event_confidence(e, base, asked_utc, dp_dk, cfg["confidence"])


def assemble(q: dict, inputs: dict, accept: dict, scenarios: dict | None = None,
             cfg=None, mcfg=None) -> dict:
    cfg, mcfg = cfg or bl._cfg(), mcfg or _mcfg()
    from bb import yrlive
    yrlive.set_asked(q)
    paths = []
    for rec in inputs.get("members", []):
        try:
            paths += events.from_ens(rec, cfg)
        except events.EventError:
            pass                              # bb baseline already logged it
    timing.check_config(mcfg)
    moves = [check_move(m, mcfg) for m in accept.get("moves", [])]
    ids = {e["id"] for e in q["events"]}
    for m in moves:
        if m["event"] not in ids:
            raise MoveError(f"move names event {m['event']}, which the case doesn't frame")
    out = []
    for e in q["events"]:
        scen = (scenarios or {}).get(e["id"])
        src = [inputs.get(k, {}).get(e["id"]) for k in ("nbm", "wpc", "wn3", "snow", "history")]
        day = inputs.get("nbm_day", {}).get(e["id"])
        if day and (src[0] or day.get("town") or day.get("ice") or day.get("engine")):   # the fitted blend's NBM input rides on the event's NBM entry, so every
            src[0] = dict(src[0] or {}, day=day)  # recomputation below sees the same p_base (4.4a); a town's curve or ice also rides alone (D2)
        fam = (inputs.get("snow_families") or {}).get(e["id"])   # the same three-family snow start as bb baseline
        row = assemble_event(e, paths, src[0], moves, scen, cfg, mcfg, *src[1:], family_entries=fam)
        if row.get("p_team") is not None and q.get("asked_utc") and "confidence" in cfg:
            row["confidence"] = event_confidence(e, paths, src + [fam], cfg, q["asked_utc"])
        out.append(row)
    return {"schema": "assembled.v1", "case": q["case"], "desk_version": mcfg["desk_version"],
            "label": bl.LABEL if all(e.get("label", bl.LABEL) == bl.LABEL for e in out) else "mixed",
            "events": out}


def run_inputs(rdir) -> dict:
    """baseline_inputs.json plus the WN3 vote entries bb baseline used (baseline.json
    `wn3_inputs`), so moves are applied to the same vote the baseline counted (JC-82)."""
    inputs = json.loads((rdir / "baseline_inputs.json").read_text())
    bp = rdir / "baseline.json"
    if bp.is_file():
        w = json.loads(bp.read_text()).get("wn3_inputs")
        if w:
            inputs["wn3"] = w
    return inputs


# Part 1 names, kept for callers and tests.
def team_before_backstop(ev_json, paths, nbm_entry, moves, cfg=None) -> dict:
    return event_probability(ev_json, paths, nbm_entry, moves, None, cfg)


def one_move_effect(ev_json, paths, nbm_entry, move, cfg=None) -> float | None:
    return event_probability(ev_json, paths, nbm_entry, [move], None, cfg)["p"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb assemble")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    try:
        rdir = bbcase.run_dir(a.case, a.run)
        q = json.loads((bbcase.case_path(a.case) / "question.json").read_text())
        inputs = run_inputs(rdir)
        accept = json.loads((rdir / "accept.json").read_text())
        sp = rdir / "scenarios.json"
        scen = json.loads(sp.read_text()) if sp.is_file() else None
        rec = assemble(q, inputs, accept, scen)
        try:                              # C3 (JC-S3-20): the models' number without a source a seat dropped;
            from bb import challenge
            rec = challenge.annotate(rec, rdir, inputs, config.load("events")["centres"])
        except Exception as e:            # noqa: BLE001
            print(json.dumps({"warning": f"without-source figure skipped: {e}"}), file=sys.stderr)
        path = rdir / "assembled.json"
        if path.exists():
            raise bbcase.CaseError(f"assembled already written: {path}")
        atomic_write(path, (json.dumps(rec, indent=1) + "\n").encode())
    except (MoveError, bbcase.CaseError, OSError, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps({"ok": True, "path": str(path.relative_to(config.ROOT))} | rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
