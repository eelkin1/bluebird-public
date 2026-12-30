"""`bb baseline`: p_base for framed events outside K-ville, part 2 (level 3.2 segment 3).

Product Document section 7 step 2 (baseline before any agent), section 10 ("Odds from
ensembles": one vote per initial-condition centre, "uncalibrated" until a fit exists) and
section 19 items 4-5 (four sub-votes before the fit, the ECMWF family capped at half the weight;
p_base = 0.5·p_raw + 0.5·p_NBM until the recalibration fit exists). No generic fit exists, so
every generic p_base is labelled "uncalibrated".

- `p_raw`: per centre, the share of members whose event statistic hits (bb.events); centres
  then get equal votes, with the ECMWF family scaled down to at most half the total weight.
- `p_nbm`: from NBM percentiles for the event's own statistic (MinT/MaxT, snowfall, ice, gust),
  read off a CDF that is linear in the normal quantile between percentiles and extended along
  the end segments (as `bb.btnbm.qmd_prob_moved` does for K-ville). Used only when the NBM
  product's window lies inside the event window, short of it by at most `nbm_window_slack_s`
  at each edge and past it by at most `nbm_window_extend_s` (0; level 3.2 segment 12).
- `p_base`: the 50/50 blend when both exist; otherwise whichever exists, and the record says
  which (`basis`). Snow, ice and wind take no member vote (JC-43), so their basis is "nbm".

Inputs come from one JSON file (written by `bb pull --full` from level 3.3; tests use fixtures):

    {"members": [<bb.ens pull record>, ...],
     "wpc": {"E2": {"product": "...", "start_utc": "...", "end_utc": "...", "p": 0.12}},   (snow, ice)
     "nbm": {"E1": {"product": "...", "cycle_utc": "...", "start_utc": "...", "end_utc": "...",
                    "pcts": {"5": v, "10": v, ...}}}}

    bb baseline --case <id> --run RUN [--inputs PATH]"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from datetime import datetime
from statistics import NormalDist

from bb import case as bbcase
from bb import config, events
from bb.output import atomic_write

LABEL = "uncalibrated"


def _cfg() -> dict:
    return config.load("events")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# ---- members -----------------------------------------------------------------------------------

def p_raw(rows: list[dict], cfg: dict | None = None, extra: dict[str, float] | None = None) -> dict | None:
    """One vote per centre; the ECMWF family capped at half the total weight. `extra` adds
    pseudo-centres with a ready chance (the WeatherNext 3 vote, JC-82), only beside real members."""
    cfg = cfg or _cfg()
    per: dict[str, list[bool]] = {}
    for r in rows:
        if r["hit"] is not None:
            per.setdefault(r["centre"], []).append(bool(r["hit"]))
    if not per:
        return None
    share = {c: sum(h) / len(h) for c, h in per.items()}
    for c, v in (extra or {}).items():
        share[c] = float(v)
        per[c] = [True]
    w = {c: 1.0 for c in share}
    fam = [c for c in w if c in set(cfg["ecmwf_family"])]
    rest = [c for c in w if c not in fam]
    cap = float(cfg["ecmwf_family_max_weight"])
    if fam and rest:
        total = sum(w.values())
        fam_w = sum(w[c] for c in fam)
        if fam_w / total > cap:
            # scale the family so it holds exactly `cap` of the total
            k = cap / (1 - cap) * sum(w[c] for c in rest) / fam_w
            for c in fam:
                w[c] *= k
    tot = sum(w.values())
    weights = {c: w[c] / tot for c in w}
    p = sum(weights[c] * share[c] for c in share)
    return {"p": p, "centres": {c: {"share": share[c], "members": len(per[c]),
                                    "weight": weights[c]} for c in share}}


# ---- NBM ---------------------------------------------------------------------------------------

def cdf_from_percentiles(pcts: dict, x: float) -> float | None:
    """F(x) from percentile values, linear in the normal quantile between percentiles."""
    nd = NormalDist()
    pts = []
    for k, v in sorted(((float(k), float(v)) for k, v in pcts.items() if v is not None),
                       key=lambda kv: kv[0]):
        if not 0 < k < 100:
            continue
        z = nd.inv_cdf(k / 100)
        if pts and v <= pts[-1][0]:
            if v < pts[-1][0]:
                continue              # crossed percentiles (rounding): keep monotone
            pts[-1] = (v, z)          # tied values: the mass sits at v, keep the upper quantile
            continue
        pts.append((v, z))
    if len(pts) < 2:
        return None
    xs = [p[0] for p in pts]
    if x <= xs[0]:
        i = 0
    elif x >= xs[-1]:
        i = len(pts) - 2
    else:
        i = max(j for j in range(len(xs) - 1) if xs[j] <= x)
    (x0, z0), (x1, z1) = pts[i], pts[i + 1]
    z = z0 + (z1 - z0) * (x - x0) / (x1 - x0)
    return nd.cdf(z)


def p_nbm(entry: dict | None, ev: events.Event, cfg: dict | None = None) -> tuple[float | None, str | None]:
    cfg = cfg or _cfg()
    if not entry:
        return None, "nbm: no percentiles for this event"
    if ev.kind == "thunder":                 # NBM's own chance over its windows (bb.nbmthunder, step 4 W1)
        p = entry.get("p")
        return (None, "nbm: no thunder chance for this event") if p is None else (float(p), None)
    slack = float(cfg["nbm_window_slack_s"])
    extend = float(cfg.get("nbm_window_extend_s", slack))
    ds = (_t(entry["start_utc"]) - ev.start).total_seconds()   # > 0: NBM starts later (short)
    de = (ev.end - _t(entry["end_utc"])).total_seconds()       # > 0: NBM ends earlier (short)
    if not (-extend <= ds <= slack and -extend <= de <= slack):
        return None, (f"nbm: {entry.get('product', 'product')} window {entry['start_utc']} to "
                      f"{entry['end_utc']} doesn't match the event window")
    F = cdf_from_percentiles(entry["pcts"], ev.threshold)
    if F is None:
        return None, "nbm: fewer than two usable percentiles"
    # P(X <= t) and P(X < t) are the same on a continuous CDF
    p = F if ev.op in ("<=", "<") else 1.0 - F
    return min(max(p, 0.0), 1.0), None


# ---- the baseline ------------------------------------------------------------------------------

def wn3_vote_use(entry: dict | None, ev: events.Event, cfg: dict) -> tuple[bool, str | None]:
    """Whether the WeatherNext 3 vote applies to this event, and why not (JC-82)."""
    vc = cfg.get("wn3_vote") or {}
    if not entry:
        return False, None
    if not vc.get("enabled"):
        return False, "wn3 vote: off in config"
    if vc.get("valid"):                      # Y-a (JC-140): the tested place, kind, season and leads
        from bb import validity
        ok, why = validity.check(vc["valid"], lat=ev.lat, lon=ev.lon, kind=ev.kind, start=ev.start,
                                 lead_h=entry.get("lead_start_h"))
        if not ok and why and not why.startswith("lead"):
            return False, f"wn3 vote: outside its valid range ({why})"
    if ev.kind not in vc.get("kinds", ["temp_min"]):
        return False, f"wn3 vote: not tested for {ev.kind}"
    if vc.get("season"):
        from zoneinfo import ZoneInfo
        st = ev.start.astimezone(ZoneInfo(vc.get("tz", "America/New_York")))
        (m1, d1), (m2, d2) = vc["season"]
        if not ((st.month, st.day) >= (m1, d1) or (st.month, st.day) <= (m2, d2)):
            return False, "wn3 vote: outside the cold season (1 Dec - 15 Mar)"
    lead = entry.get("lead_start_h")
    if lead is None or not entry.get("hourly"):
        return False, "wn3 vote: record has no hourly percentiles or lead"
    for g in vc.get("groups", []):
        if lead <= float(g["max_lead_h"]):
            return (True, None) if g.get("enters") else (False, f"wn3 vote: {g['name']} did not enter")
    return False, f"wn3 vote: lead {lead:.0f} h is beyond the tested range"


def wn3_vote_p(entry: dict, ev: events.Event, cfg: dict, delta_k: float = 0.0) -> float:
    """The WN3 event chance in the live form (largest hourly chance), with the event line moved
    by -delta_k: a direct temperature move shifts WN3 like the members (spread moves don't)."""
    k = config.load("wn3")["kville"]
    thr = ev.threshold - delta_k
    ps = []
    for a, b, c in entry["hourly"]:
        sig = max((c - a) / (2 * float(k["z90"])), float(k["sigma_floor_k"]))
        below = NormalDist().cdf((thr - b) / sig)
        ps.append(below if ev.kind == "temp_min" else 1 - below)
    return max(ps)


def split_temp(ev: events.Event, entry: dict | None) -> tuple[events.Event, float | None]:
    """JC-FX-9: a low or high asked over more days than the members reach. (the part they cover, past years' chance for the rest);
    (ev, None) when they reach the end."""
    cut, rest = (entry or {}).get("split_end_utc"), ((entry or {}).get("history_rest") or {}).get("p")
    if ev.kind not in ("temp_min", "temp_max") or not cut or rest is None:
        return ev, None
    return dataclasses.replace(ev, end=_t(cut)), float(rest)


def join(ev: events.Event, part: float, rest: float) -> float:
    """One chance for the whole window from its two parts, taken as independent (JC-89): "20 or colder at least once" needs either part,
    "never colder than 32" needs both."""
    either = (ev.kind == "temp_min") == (ev.op in ("<", "<="))
    return 1 - (1 - part) * (1 - rest) if either else part * rest


def event_baseline(ev_json: dict, paths: list[events.MemberPath], nbm_entry: dict | None,
                   cfg: dict | None = None, wpc_entry: dict | None = None, wn3_entry: dict | None = None,
                   snow_entry: dict | None = None, history_entry: dict | None = None,
                   nbm_day_entry: dict | None = None, family_entries: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    out = {"event": ev_json["id"], "label": LABEL, "issuer": "baseline", "gaps": []}
    try:
        ev = events.parse(ev_json, cfg)
    except events.EventError as e:
        return out | {"kind": None, "p_base": None, "basis": None, "gaps": [str(e)]}
    out["kind"] = ev.kind
    if nbm_entry and set(nbm_entry) == {"day"}:     # bb.assemble past the Blend's three days: only a town's curve rides here (level D2)
        nbm_day_entry, nbm_entry = nbm_day_entry or nbm_entry["day"], None
    elif nbm_day_entry is None and nbm_entry:
        nbm_day_entry = nbm_entry.get("day")
    seen, t_rest = split_temp(ev, snow_entry)
    rows = events.member_hits(paths, seen, cfg)
    if ev.kind == "temp_max":                # level 5.3 R2 (JC-187): per-centre high bias, where it passed
        from bb import yrlive
        shift, note = yrlive.high_shift(ev)
        if shift:
            for r in rows:
                if r["value"] is not None and r["source"] in shift:
                    r["value"] = r["value"] - shift[r["source"]]
                    r["hit"] = ev.hit(r["value"])
            out["high_bias_k"], out["high_bias_note"] = shift, note
    use, why = wn3_vote_use(wn3_entry, ev, cfg)
    qv = wn3_vote_p(wn3_entry, ev, cfg) if use else None
    if why:
        out["gaps"].append(why)
    raw = p_raw(rows, cfg, {"wn3": qv} if qv is not None else None)
    ps = None                 # snow from GEFS members (JC-85): a snow_total event's member share
    if ev.kind in ("snow_total", "precip_total") and snow_entry and snow_entry.get("p") is not None \
            and cfg.get("snow_members", {}).get("enabled"):
        ps = float(snow_entry["p"])
    split = None              # JC-89: members cover only the first part; past years the rest
    if ps is not None and snow_entry.get("split_end_utc"):
        rest = (snow_entry.get("history_rest") or {}).get("p")
        if rest is None:
            out["gaps"].append("snow members cover only part of the window and past years gave no "
                               "number for the rest")
            ps = None
        else:
            split = {"p_part": ps, "p_rest": float(rest), "end_utc": snow_entry["split_end_utc"],
                     "rest_years": snow_entry["history_rest"].get("years"),
                     "rest_hits": snow_entry["history_rest"].get("hits")}
            ps = 1 - (1 - ps) * (1 - float(rest))   # either part (independent parts)
    blend = None
    if ps is not None and family_entries and cfg.get("snow_families", {}).get("blend"):
        votes = {"noaa": ps} | {cfg["centres"].get(k, k): float(v["p"]) for k, v in family_entries.items()
                                if v.get("p") is not None}
        if len(votes) > 1:
            blend = {"p_gefs": ps, "votes": votes}
            ps = sum(votes.values()) / len(votes)
    mem = "precip_members" if ev.kind == "precip_total" else "snow_members"   # JC-93
    if cfg["member_sources"][ev.kind] and raw is None:
        out["gaps"].append("members: none with a value inside the window")
    pn, gap = p_nbm(nbm_entry, ev, cfg)
    ice = (nbm_day_entry or {}).get("ice") if ev.kind == "ice_total" else None
    wp = None
    if ev.kind in ("snow_total", "ice_total") and wpc_entry and wpc_entry.get("p") is not None:
        wp = float(wpc_entry["p"])          # section 12 step 5: WPC's probability, taken directly
    if gap and wp is None and not ice:
        out["gaps"].append(gap)
    code = (nbm_day_entry or {}).get("engine") if ev.kind == "precip_total" else None      # the trained code (bb.engine), only while it is switched on
    if code and (code.get("p") is not None or pn is not None):
        pb, basis = (float(code["p"]), "engine") if code.get("p") is not None else (pn, "nbm")
    elif ps is not None and ev.kind in ("snow_total", "precip_total"):
        shorts = [x for x in (pn, wp) if x is not None]
        short = sum(shorts) / len(shorts) if shorts else None
        from bb import snowstart
        pb, _ = snowstart.combine({"ensembles": ps}, short)
        tag = "+".join(n for n, x in (("nbm", pn), ("wpc", wp)) if x is not None)
        basis = (f"{mem}+history" if split else mem) + (f"+{tag}" if tag else "")
    elif ev.kind == "gust_max" and family_entries and raw is None and cfg.get("snow_families", {}).get("blend"):
        from bb import snowstart
        votes = {cfg["centres"].get(k, k): v.get("p") for k, v in family_entries.items()}
        pb, _ = snowstart.combine(votes, pn)
        basis = "gust_families" + ("+nbm" if pn is not None else "")
        blend = {"votes": {k: v for k, v in votes.items() if v is not None}, "untested": True}
    elif ice:                               # level D2 part 3: the ensembles' tested freezing rain, half of it where WPC's own odds reach
        pb, basis = (float(ice["p"]), "ice_members") if wp is None else (0.5 * float(ice["p"]) + 0.5 * wp, "ice_members+wpc")
    elif pn is None and wp is not None:
        pb, basis = wp, "wpc"
    elif pn is not None and wp is not None:
        pb, basis = 0.5 * pn + 0.5 * wp, "nbm+wpc"
    elif ps is not None and pn is not None:
        pb, basis = 0.5 * ps + 0.5 * pn, f"{mem}+nbm"
    elif ps is not None:
        pb, basis = ps, (f"{mem}+history" if split else mem)
    elif raw is not None and pn is not None:
        pb, basis = 0.5 * raw["p"] + 0.5 * pn, "members+nbm"
    elif raw is not None and t_rest is not None:
        pb, basis = join(ev, raw["p"], t_rest), "members+history"
        split = {"p_part": None, "p_rest": t_rest, "end_utc": snow_entry["split_end_utc"],
                 "rest_years": snow_entry["history_rest"].get("years"), "rest_hits": snow_entry["history_rest"].get("hits")}
    elif raw is not None:
        pb, basis = raw["p"], "members"
    elif pn is not None:
        pb, basis = pn, "nbm"
    elif history_entry and history_entry.get("p") is not None and cfg.get("history", {}).get("enabled"):
        pb, basis = float(history_entry["p"]), "history"     # JC-86: no model reaches the window
    else:
        pb, basis = None, None
    if ev.kind == "thunder" and pn is not None:
        out["label"] = nbm_entry.get("label", LABEL)       # calibrated only where the correction was tested
        out["thunder"] = {k: nbm_entry.get(k) for k in ("p_nbm", "cycle_utc", "start_utc", "end_utc", "exact", "windows")}
    if ice:
        out["ice_members"] = ice
        if wp is None:                      # the average with WPC wasn't tested
            out["label"] = ice.get("label", LABEL)
    fb, fwhy = None, None
    if pb is not None:                     # level 4.4a: the fitted blend where T2 shipped (JC-161)
        from bb import yrlive
        fb, fwhy = yrlive.f_entry(ev, paths, nbm_day_entry, wn3_entry)
    town = (nbm_day_entry or {}).get("town")     # level D2: the town temperature curve, made at the pull (bb.townlive)
    if fb is None and town:
        fb = town
    if fwhy:
        out["gaps"].append(fwhy)
    p_g, basis_g = pb, basis
    if fb is not None:
        pb, basis = fb["p"], "fitted_blend"
        out["label"] = fb.get("label", "calibrated")   # KRDU winter highs: F's number, labelled uncalibrated (D1)
    h = history_entry or {}
    return out | {"p_uncalibrated": p_g if fb is not None else None, "basis_uncalibrated": basis_g if fb is not None else None,
                  "fitted_blend": fb,"p_history": h.get("p"), "history_years": h.get("years"), "history_hits": h.get("hits"), "history_days": h.get("days"), "p_raw": None if raw is None else raw["p"],
                  "centres": None if raw is None else raw["centres"],
                  "p_nbm": pn, "nbm_product": (nbm_entry or {}).get("product"),
                  "p_snow_members": ps,
                  "snow_blend": blend,
                  "snow_product": (snow_entry or {}).get("product") if ps is not None else None,
                  "snow_members_n": (snow_entry or {}).get("n") if ps is not None else None,
                  "members_total_p10_m": (snow_entry or {}).get("total_p10_m") if ps is not None and not split else None,
                  "members_total_p50_m": (snow_entry or {}).get("total_p50_m") if ps is not None and not split else None,
                  "members_total_p90_m": (snow_entry or {}).get("total_p90_m") if ps is not None and not split else None,
                  "p_snow_members_part": split["p_part"] if split else None,
                  "p_history_rest": split["p_rest"] if split else None,
                  "history_rest_years": split["rest_years"] if split else None,
                  "history_rest_hits": split["rest_hits"] if split else None,
                  "snow_split_end_utc": split["end_utc"] if split else None,
                  "p_wpc": wp, "wpc_product": (wpc_entry or {}).get("product") if wp is not None else None,
                  "p_wn3_vote": qv if raw is not None else None,
                  "wn3_ref": (wn3_entry or {}).get("ref") if qv is not None and raw is not None else None,
                  "p_base": pb, "basis": basis,
                  "members_used": sum(1 for r in rows if r["hit"] is not None)}


NO_NUMBER = 4


def baseline(q: dict, inputs: dict, cfg: dict | None = None) -> dict:
    cfg = cfg or _cfg()
    from bb import yrlive
    yrlive.set_asked(q)
    paths: list[events.MemberPath] = []
    gaps = []
    for rec in inputs.get("members", []):
        try:
            paths += events.from_ens(rec, cfg)
        except events.EventError as e:
            gaps.append(str(e))     # a source with off-step values is dropped whole
    evs = [event_baseline(e, paths, inputs.get("nbm", {}).get(e["id"]), cfg, inputs.get("wpc", {}).get(e["id"]),
                          inputs.get("wn3", {}).get(e["id"]), inputs.get("snow", {}).get(e["id"]),
                          inputs.get("history", {}).get(e["id"]), inputs.get("nbm_day", {}).get(e["id"]),
                          (inputs.get("snow_families") or {}).get(e["id"]))
           for e in q["events"]]
    for e in evs:
        fam = (inputs.get("snow_families") or {}).get(e["event"])
        if fam:
            e["snow_families"] = {k: {x: v.get(x) for x in ("label", "p", "n", "members_hit", "init_utc",
                                                           "total_p50_m", "total_p90_m")} for k, v in fam.items()}
        side = (inputs.get("snow_beside") or {}).get(e["event"])
        if side:
            e["snow_beside"] = side
    for e in evs:
        ns = (inputs.get("nbm_snow") or {}).get(e["event"])
        if ns and ns.get("days"):
            e["nbm_snow"] = {"cycle": ns.get("cycle"), "days": ns["days"]}
    labels = {e.get("label", LABEL) for e in evs}
    out = {"schema": "baseline.v1", "case": q["case"], "label": labels.pop() if len(labels) == 1 else "mixed",
           "events": evs, "gaps": gaps}
    if inputs.get("wn3"):
        out["wn3_inputs"] = inputs["wn3"]          # bb assemble reads these, so moves see the same vote
    return out


def wn3_inputs(case_id: str, ref: str) -> dict:
    """{event id: entry} from the case's `bb wn3 event` record (bb.desk wn3)."""
    rec = json.loads((bbcase.case_path(case_id) / "data" / f"{ref}.json").read_text())
    if rec.get("command") != "bb wn3 event":
        raise ValueError(f"{ref} is not a bb wn3 event record")
    return {e["event"]: {"ref": ref, "init_utc": e["init_utc"], "lead_start_h": e.get("lead_start_h"),
                         "hourly": e.get("hourly"), "source": e.get("source"), "p_shown": e["p"],
                         "grid_hourly": e.get("grid_hourly"), "grid_init_utc": e.get("grid_init_utc")}
            for e in rec["data"]["events"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb baseline")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--inputs")
    ap.add_argument("--wn3", help="ref of the case's bb wn3 event record (the WN3 vote, JC-82)")
    a = ap.parse_args(argv)
    try:
        cdir = bbcase.case_path(a.case)
        rdir = bbcase.run_dir(a.case, a.run)
        q = json.loads((cdir / "question.json").read_text())
        ipath = a.inputs or str(rdir / "baseline_inputs.json")
        inputs = json.loads(open(ipath).read())
        if a.wn3:
            inputs["wn3"] = wn3_inputs(a.case, a.wn3)
        rec = baseline(q, inputs)
        path = rdir / "baseline.json"
        if path.exists():
            raise bbcase.CaseError(f"baseline already written: {path}")
        atomic_write(path, (json.dumps(rec, indent=1) + "\n").encode())
    except (bbcase.CaseError, OSError, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    rel = str(path.relative_to(config.ROOT))
    if not any(e.get("p_base") is not None for e in rec["events"]):
        print(json.dumps({"ok": False, "no_number": True, "path": rel,
                          "error": "NO NUMBER: no event has a baseline; code can't number this question"} | rec))
        return NO_NUMBER
    print(json.dumps({"ok": True, "path": rel} | rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
