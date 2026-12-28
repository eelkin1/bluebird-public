"""`bb grace`: the K-ville baseline for nights 1-7, written as app cards (level 2.4 segment 12).

One run, issued at the 16:22 baseline on date D:

`compute` is pure given the raw rows and models, so tests replay stored days offline.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from bb import (archive, backtest, btecall, btens, btfit, btgrace, btlead, btleadfit, btnbm, btq,
                btscore, cards, config, grace, gracecard, kvtext, readings, vtec)

ISSUANCE = "16:22"
LEADS = range(1, 8)
OUT = Path("out/grace.json")


def _cfg() -> dict:
    return config.load("backtest")


def _tz() -> str:
    return config.load("climo")["night"]["tz"]


def targets(today: date) -> list[tuple[date, int]]:
    return [(today + timedelta(days=d - 1), d) for d in LEADS]


def stub_night(d: date, cfg: dict) -> dict:
    """A nights-table row with no truth, so the feature tables include a live night."""
    row = {"night": d.isoformat(), "winter": str(d.year if d.month < 7 else d.year + 1),
           "week": str(btecall.week_of(d, cfg))}
    for c in backtest.CPS:
        row |= {f"y_krdu_{c}": "", f"y_rtma_{c}": "", f"krdu_min_{c}_k": ""}
    return row


# ----- live models ------------------------------------------------------------------------
class Models:
    """The shipped models, each fitted on every backtest winter."""

    def __init__(self, cfg: dict | None = None, inp: btecall.Inputs | None = None):
        self.cfg = cfg or _cfg()
        inp = inp or btecall.Inputs(self.cfg)
        # [shipped, fallback], e.g. ["B", "A"]: B needs ECMWF; a night without it uses A
        self.variants = btfit.shipped_variants(self.cfg)
        self.by_variant = {v: {spec: self._fit_night1(spec, inp, v) for spec in ("shift_start", "06:00")}
                           for v in self.variants}
        self.night1 = self.by_variant[self.variants[0]]
        lead_table = btleadfit.table(btleadfit.load_raw(self.cfg), cfg=self.cfg)
        self.lead = btleadfit.Pooled(self.cfg).fit(btleadfit.usable(lead_table, "s"), "s")
        # nights 2-7: [shipped, fallback], e.g. ["C", "B"] once WN3 entered nights 2-7 (JC-90 verdict):
        # C = the pooled lead model plus x_wn3 from the issuance day's 0.1 deg grid temperature
        self.lead_variants = lead_variants(self.cfg)
        self.lead_by = {"B": self.lead}
        if "C" in self.lead_variants:
            from bb import btwn3lead
            rows = btleadfit.usable(btwn3lead.add_wn3(lead_table, btwn3lead.load_grid(None), "s"), "s",
                                    btwn3lead.C_IN)
            self.lead_by["C"] = btleadfit.Pooled(self.cfg, inputs=btwn3lead.C_IN).fit(rows, "s")
        self.coef = gracecard.callmodel_coefficients()
        self.extras = json.loads((config.ROOT / self.cfg["ecall"]["out_dir"] / "grace_extras.json").read_text())

    def _fit_night1(self, spec: str, inp: btecall.Inputs, variant: str = "A",
                    issuance: str = ISSUANCE, station: dict | None = None) -> btfit.Model:
        c = btq.cfg_at(spec, self.cfg)
        nights = btq.nights_at(c, inp.nights) if spec != "shift_start" else inp.nights
        rows = [r for r in btfit.table(c, nbm_rows=btnbm.features(inp.raw.nbm, c),
                                       ens_rows=btens.features(inp.raw.ens, c), obs=inp.raw.obs, nights=nights)
                if r["issuance"] == issuance]
        names = btfit.inputs(variant, issuance)
        if "wn3" in names:     # C or S: the WN3 archive pull's night-1 records (JC-90, prereg A2)
            from bb import btwn3
            rows = btwn3.add_wn3(rows, btwn3.load_station(None) if station is None else station, bcfg=c)
        from bb import btstack
        return btstack.fit(variant, rows, issuance, "s", c)

    def sigma_upd_k(self, lead: int) -> float:
        return float(self.extras["sigma_upd"][str(lead)]["rms_k"])


def lead_variants(cfg: dict) -> list[str]:
    """[shipped, fallback] for nights 2-7 (config backtest fit.lead_shipped / lead_fallback)."""
    f = cfg["fit"]
    out = [f.get("lead_shipped", "B")]
    if f.get("lead_fallback") and f["lead_fallback"] not in out:
        out.append(f["lead_fallback"])
    if btfit.wn3_purged():          # C is the only lead variant with WN3 (btwn3lead.C_IN)
        out = [v for v in out if v != "C"] or ["B"]
    return out


def lead_q(model: btleadfit.Pooled, lead_raw: list[dict], nights: dict, night: str, lead: int,
           cfg: dict, shift_k: float = 0.0, wn3_grid: dict | None = None) -> float | None:
    """The pooled lead model's probability, averaged over the app offset with the jitter.
    A model with the wn3 input reads x_wn3 from `wn3_grid` (issuance day -> grid record)."""
    base = btscore.moved(backtest.lines_k(), shift_k)
    total = 0.0
    for delta, wt in btq.nodes(cfg):
        lines = btscore.moved(base, -delta)
        rows = [r for r in btleadfit.table(lead_raw, lines, cfg, nights=nights)
                if r["night"] == night and r["lead"] == lead]
        if "wn3" in model.inputs:
            from bb import btwn3lead
            rows = btwn3lead.add_wn3(rows, wn3_grid or {}, "s", lines)
        rows = [r for r in rows if all(r[f"x_{k}"] is not None for k in model.inputs)]
        if not rows:
            return None
        total += wt * float(model.predict(rows[:1])[0])
    return total


# ----- fetch -------------------------------------------------------------------------------
def ice_snow(today: date, night: date, cycle: datetime, *, idx_getter, msg_getter, decode, mcfg) -> dict:
    """Largest 6-hour NBM P(ice >= 0.01 in.) and P(snow > 2 in.) over 18:00 to S of `night`,
    from the run usable at today's issuance (btgrace's rule, any lead)."""
    tz = _tz()
    pt = config.place("zip27708")
    start = archive.night_window_utc(night, tz, 18, 6)[0]
    end = backtest.checkpoint_utc(night, backtest.shift_start(night), tz)
    fh = btgrace.window_hours(cycle, start, end)
    from bb import grib
    texts = grib.fetch_text_many([btnbm._url(mcfg, "core", cycle, f) + ".idx" for f in fh], 4, idx_getter)
    jobs = btgrace.jobs_for(cycle, dict(zip(fh, texts)), mcfg)
    msgs = grib.fetch_messages([(u, e) for *_, u, e in jobs], workers=4, getter=msg_getter)
    best = {"ice": 0.0, "snow": 0.0}
    for (name, *_), msg in zip(jobs, msgs):
        _, vals = decode(msg, [(pt["lat"], pt["lon"])])
        best[name] = max(best[name], float(vals[0][0]) / 100.0)
    return {"p_ice_001in": round(best["ice"], 4), "p_snow_2in": round(best["snow"], 4)}


def patient(call, waits: list[float], sleep=None):
    """`call()`, retried after each wait in `waits` on a network error (OSError); the last
    error is raised. bb.net's own retries are seconds apart; a reset IEM server needs longer."""
    import time
    sleep = sleep or time.sleep
    for w in waits:
        try:
            return call()
        except OSError:
            sleep(float(w))
    return call()


def fetch(today: date, *, evts: list[dict] | None = None, **getters) -> dict:   # pragma: no cover - network
    """Raw rows for one live run (each fetcher is the backtest's own)."""
    from bb import grib, rtmahist
    mcfg = config.load("models")
    g = {"idx_getter": getters.get("idx_getter", grib.http_get),
         "msg_getter": getters.get("msg_getter", btnbm._nocache_get)}
    nbm = btnbm.night_rows(today, idx_getter=g["idx_getter"], msg_getter=g["msg_getter"])
    ens_rows = btens.night_rows("gefs", today)
    # ECMWF for model B, through the backtest's own reader (12Z run at 16:22, 6-hourly instants,
    # pf01-pf50); a failed pull comes back as a gap row and the night falls back to model A
    from bb import btecmwf
    ens_rows += btecmwf.night_rows(today, aws=True)
    lead = btlead.date_rows(today, [t for t in targets(today) if t[1] >= 2], **g)
    if evts is None:
        evts = patient(lambda: vtec.events(mcfg["vtec"]["zone"], today - timedelta(days=3),
                                           today + timedelta(days=1)),
                       mcfg["vtec"].get("live_retry_waits_s", []))
    cycle = btnbm.cycles(today, ISSUANCE, mcfg)["qmd"]
    inputs = {}
    for night, d in targets(today):
        try:
            inputs[night.isoformat()] = ice_snow(today, night, cycle, decode=rtmahist.values_at, mcfg=mcfg, **g)
        except (OSError, LookupError) as e:
            inputs[night.isoformat()] = {"gap": str(e)[:120]}
    return {"issued": today.isoformat(), "nbm": nbm, "ens": ens_rows, "lead": lead, "obs": {},
            "inputs": inputs, "evts": evts, "wn3": wn3_live(today), "wn3_grid": wn3_live_grid(today),
            "ens_icesnow": ens_icesnow_live(today, inputs)}


def ens_icesnow_live(today: date, inputs: dict, now: datetime | None = None,
                     getter=None) -> dict:   # pragma: no cover - network
    """GEFS member shares of ice and snow for the nights NBM core can't reach (fix thread
    t20261212T124720Z, JC-F1). {night: {p_snow_2in, p_ice_001in, n, cycle} or {gap}}."""
    from bb import ens, grib, kvicesnow
    c = kvicesnow.cfg()
    if not c.get("live"):
        return {}
    need = [d for d, _ in targets(today) if "gap" in inputs.get(d.isoformat(), {"gap": 1})
            or "p_ice_001in" not in inputs.get(d.isoformat(), {})]
    if not need:
        return {}
    tz = _tz()
    wins = {d: (archive.night_window_utc(d, tz, 18, 6)[0], backtest.checkpoint_utc(d, backtest.shift_start(d), tz))
            for d in need}
    now = now or datetime.now(timezone.utc)
    out = {}
    try:
        init = ens.plan_cycle("gefs", now, max(b for _, b in wins.values()))
        if init is None:
            raise LookupError("no GEFS run reaches night 7 yet")
        hours = {d: kvicesnow.gefs_buckets(init, a, b, c) for d, (a, b) in wins.items()}
        vals = kvicesnow.gefs_pull_hours(init, kvicesnow.gefs_files(sorted({f for h in hours.values() for f in h})),
                                         config.place(c["backtest"]["place"]), getter or grib.http_get)
        for d in need:
            sh = kvicesnow.shares(kvicesnow.gefs_events(vals, hours[d], c), c)
            out[d.isoformat()] = ({"gap": f"only {sh['n']} of {len(ens._src('gefs')['members'])} GEFS members"}
                                  if sh["n"] < int(c["min_members"]) else
                                  dict(sh, cycle=init.strftime("%Y%m%dT%HZ")))
    except (OSError, LookupError) as e:
        out = {d.isoformat(): {"gap": str(e)[:120]} for d in need}
    return out


def wn3_live_18z(today: date) -> dict:
    """Tonight's 18Z WN3 record (no fallback), for the 21:34+ ladder refreshes (JC-104)."""
    return wn3_live(today, hours=[18])


def wn3_live(today: date, hours: list[int] | None = None) -> dict:
    """Tonight's WN3 record from the wn3-cache branch: the 12Z run of today (06Z fallback), in the
    archive record shape, keyed by night. {} if absent (C then falls back to B, then A)."""
    if btfit.wn3_purged():
        return {}
    try:
        from bb import wn3cache
        cache = wn3cache.load()
    except (OSError, RuntimeError, ValueError):
        return {}
    k = config.load("wn3")["kville"]
    for hour in hours or [k["run_hour_utc"], *k["fallback_run_hours_utc"]]:
        s = cache.products.get((f"{today:%Y%m%d}T{hour:02d}Z", k["point"], "station"))
        if s is not None:
            var = k["variable"]
            return {today.isoformat(): {"init": f"{s.init:%Y-%m-%dT%HZ}", "lead_h": [int(h) for h in s.lead_h],
                                        **{st: [float(v) for v in s.values[f"{var}_{st}"]] for st in ("p10", "p50", "p90")}}}
    return {}


def wn3_live_grid(today: date, cache=None) -> dict:
    """Today's 0.1 deg grid temperature_2m record for nights 2-7, from the wn3-cache surface
    product of today's 12Z run (06Z fallback), in the archive grid shape {init, hours [first,
    last], p10, p50, p90}, keyed by issuance day. Hours stop at the first gap (never interpolated).
    {} if absent (nights 2-7 then use model B)."""
    if btfit.wn3_purged():
        return {}
    try:
        if cache is None:
            from bb import wn3cache
            cache = wn3cache.load()
    except (OSError, RuntimeError, ValueError):
        return {}
    k = config.load("wn3")["kville"]
    for hour in [k["run_hour_utc"], *k["fallback_run_hours_utc"]]:
        s = cache.products.get((f"{today:%Y%m%d}T{hour:02d}Z", k["point"], "surface"))
        if s is None or "temperature_2m_p50" not in s.values:
            continue
        hs = [int(h) for h in s.lead_h]
        idx = {h: i for i, h in enumerate(hs)}
        if not hs:
            continue
        first = last = hs[0]
        while last + 1 in idx:
            last += 1
        rec = {"init": f"{s.init:%Y-%m-%dT%HZ}", "hours": [first, last]}
        for st in ("p10", "p50", "p90"):
            v = s.values[f"temperature_2m_{st}"]
            rec[st] = [float(v[idx[h]]) for h in range(first, last + 1)]
        return {today.isoformat(): rec}
    return {}


def wn3_display(raw: dict, night: str, counted: bool) -> dict | None:
    """The night-1 card's WeatherNext line: its own chance from the pre-registered feature (raw,
    uncalibrated), shown whether or not it is counted, with Google's attribution."""
    rec = (raw.get("wn3") or {}).get(night)
    if not rec:
        return None
    from bb import btwn3
    x = btwn3.wn3_x(rec, date.fromisoformat(night), "s", backtest.lines_k(),
                    float(config.load("kville")["threshold"]["w32"]))
    if x is None:
        return None
    p = 1 / (1 + float(np.exp(-x)))
    pct, cycle = int(round(100 * p)), rec["init"][-3:]
    text = (f"WeatherNext alone ({cycle} run): {pct}%. "
            + ("Counted in the number above." if counted else "Shown only; not counted in the number above."))
    return {"p_pct": pct, "cycle": cycle, "counted": counted, "text": text,
            "credit": config.load("wn3")["attribution"]}


def others_cold(raw: dict, models: Models, nights: dict, night: str, inp: dict, coef: dict) -> float | None:
    """Tonight's cold chance from the same formula without WeatherNext (model B), or None."""
    m = models.by_variant.get("B")
    q = m and gracecard.live_q(m["shift_start"], raw["nbm"], raw["ens"], raw["obs"], nights, night, ISSUANCE, "shift_start", variant="B")
    return None if q is None else gracecard.night_numbers(q, q, inp, coef)["paths"]["cold"]


def wn3_gap(alone_pct: int, cold: float, shown: float, others: float | None) -> str:
    """Why the card's number sits far from WeatherNext's own chance: the formula starts from the other models and WeatherNext only
    adjusts it (bb.btstack, bb.btwn3). "" when they're close, or when ice or snow, not the cold formula, makes the difference."""
    from bb import render
    far = float(config.load("wn3")["kville"]["say_why_points"])
    low = alone_pct - 100 * cold > 0
    if abs(alone_pct - 100 * cold) < far or abs(alone_pct - 100 * shown) < far or low != (alone_pct - 100 * shown > 0):
        return ""
    say = f", which say {render.display_pct(others)}%," if others is not None else ""
    return (f" That number is far {'lower' if low else 'higher'} because it starts from the other models{say} and WeatherNext only adjusts it, "
            "by as much as past nights showed it should.")


# ----- compute -----------------------------------------------------------------------------
def warnings_at(evts: list[dict], today: date, night: date) -> list[str]:
    tz = _tz()
    storm = config.load("kville")["grace_paths"]["snow"]["storm_warnings"]
    start = archive.night_window_utc(night, tz, 18, 6)[0]
    end = backtest.checkpoint_utc(night, backtest.shift_start(night), tz)
    return btgrace.warnings_for(evts, archive.issuance_utc(today, ISSUANCE, tz), start, storm, end)


def nws_at(evts: list[dict], today: date, night: date) -> list[str]:
    tz = _tz()
    start = archive.night_window_utc(night, tz, 18, 6)[0]
    s = backtest.checkpoint_utc(night, backtest.shift_start(night), tz)
    return btgrace.nws_products(evts, archive.issuance_utc(today, ISSUANCE, tz), start, s)


def model_runs(raw: dict) -> list[dict]:
    seen = set()
    for r in raw["nbm"]:
        if r.get("field") != "gap" and r.get("cycle"):
            seen.add((f"nbm_{r['product']}", r["cycle"]))
    for r in raw["ens"]:
        if r.get("kind") != "gap" and r.get("cycle"):
            seen.add((r["source"], r["cycle"]))
    for r in raw["lead"]:
        if r.get("field") != "gap" and r.get("cycle"):
            seen.add(({"core": "nbm_core", "qmd": "nbm_qmd", "tmin": "gefs"}[r["product"]], r["cycle"]))
    out = []
    for m, c in sorted(seen):
        out.append({"model": m, "cycle_utc": datetime.strptime(c, "%Y%m%dT%HZ").strftime("%Y-%m-%dT%H:00:00Z")})
    return out


def shadow_q(raw: dict, models: Models, nights: dict, night: str, lead: int, used: str | None,
             q_used: float) -> dict:
    """Every model's cold-path q at S beside the shipped one, plus WeatherNext alone (its own
    uncalibrated max_h P_h), so the ledger can score the shipped model against B in season
    (prereg wn3-entry section 7"""
    out: dict = {}
    if lead == 1:
        for v in models.variants:
            if v == used:
                out[v] = round(q_used, 4)
                continue
            q = gracecard.live_q(models.by_variant[v]["shift_start"], raw["nbm"], raw["ens"], raw["obs"],
                                 nights, night, ISSUANCE, "shift_start", variant=v, wn3=raw.get("wn3"))
            out[v] = None if q is None else round(q, 4)
        line = wn3_display(raw, night, counted=False)
        x = None
        if line:
            from bb import btwn3
            rec = (raw.get("wn3") or {}).get(night)
            x = btwn3.wn3_x(rec, date.fromisoformat(night), "s", backtest.lines_k(),
                            float(config.load("kville")["threshold"]["w32"]))
    else:
        for v in getattr(models, "lead_variants", ["B"]):
            if v == used:
                out[v] = round(q_used, 4)
                continue
            q = lead_q(models.lead_by[v], raw["lead"], nights, night, lead, models.cfg, wn3_grid=raw.get("wn3_grid"))
            out[v] = None if q is None else round(q, 4)
        x = None
        rec = (raw.get("wn3_grid") or {}).get(raw["issued"])
        if rec:
            from bb import btwn3lead
            x = btwn3lead.grid_x(rec, date.fromisoformat(night), "s", backtest.lines_k(),
                                 float(config.load("kville")["threshold"]["w32"]))
    out["wn3_alone"] = None if x is None else round(1 / (1 + float(np.exp(-x))), 4)
    return out


def source_line(nights: list[dict]) -> None:
    """Review call 10: one line, on every GEFS-filled night's card, naming the filled nights, the members,
    the run and the place (code writes it; the page shows it once)."""
    filled = [n for n in nights if "icesnow_n" in n["payload"]]
    if not filled:
        return
    e = grace.paths_cfg()["ens"]
    leads = sorted(n["lead"] for n in filled)
    names = (f"Nights {leads[0]}-{leads[-1]}" if len(leads) > 1 and leads == list(range(leads[0], leads[-1] + 1))
             else ("Night " if len(leads) == 1 else "Nights ") + ", ".join(str(x) for x in leads))
    n_min = min(n["payload"]["icesnow_n"] for n in filled)
    cyc = filled[0]["payload"]["icesnow_cycle"]
    run = f"{cyc[-3:-1]}Z run" if len(cyc) >= 3 else "latest run"
    line = e["label"].format(nights=names, n=n_min, of=e["members_total"], run=run, place=e["place_name"])
    for n in filled:
        n["payload"]["paths_source"] = line


def compute(raw: dict, models: Models, programmed: dict[str, str] | None = None,
            storm_grace_last_night: bool | None = None) -> list[dict]:
    """Every night's numbers and card payload, ranked. A night whose q can't be computed
    gets status 'gap' and no numbers (never a made-up value)."""
    cfg = models.cfg
    today = date.fromisoformat(raw["issued"])
    nights = {d.isoformat(): stub_night(d, cfg) for d, _ in targets(today)}
    programmed = programmed or {}
    out = []
    for night_d, lead in targets(today):
        night = night_d.isoformat()
        used = None
        if lead == 1:
            q_s = q_06 = q_cold = q_warm = None
            for v in models.variants:      # shipped first; the fallback only if its inputs are missing
                m = models.by_variant[v]
                w = raw.get("wn3")
                q_s = gracecard.live_q(m["shift_start"], raw["nbm"], raw["ens"], raw["obs"], nights,
                                       night, ISSUANCE, "shift_start", variant=v, wn3=w)
                if q_s is None:
                    continue
                used = v
                q_06 = gracecard.live_q(m["06:00"], raw["nbm"], raw["ens"], raw["obs"], nights,
                                        night, ISSUANCE, "06:00", variant=v, wn3=w)
                q_cold, q_warm = (gracecard.live_q(m["shift_start"], raw["nbm"], raw["ens"], raw["obs"],
                                                   nights, night, ISSUANCE, "shift_start", shift_k=k, variant=v, wn3=w)
                                  for k in (1.0, -1.0))
                break
            coef = models.coef
        else:
            q_s = q_cold = q_warm = None
            g = raw.get("wn3_grid")
            for v in getattr(models, "lead_variants", ["B"]):   # shipped first; B if WN3 is missing
                m = models.lead_by[v] if hasattr(models, "lead_by") else models.lead
                q_s = lead_q(m, raw["lead"], nights, night, lead, cfg, wn3_grid=g)
                if q_s is None:
                    continue
                used = v
                q_cold, q_warm = (lead_q(m, raw["lead"], nights, night, lead, cfg, shift_k=k, wn3_grid=g)
                                  for k in (1.0, -1.0))
                break
            q_06 = None                                       # JC-21: Number B for night 1 only
            coef = gracecard.IDENTITY
        if q_s is None:
            out.append({"night": night, "lead": lead, "status": "gap", "reason": "temperature guidance missing"})
            continue
        inp = dict(raw["inputs"].get(night, {}))
        missing = ["ice", "snow"] if ("gap" in inp or "p_ice_001in" not in inp) else []
        inp.pop("gap", None)
        ens_is = (raw.get("ens_icesnow") or {}).get(night) or {}
        from_ens = (bool(missing) and "gap" not in ens_is and ens_is.get("p_ice_001in") is not None
                    and int(ens_is.get("n") or 0) >= int(grace.paths_cfg()["ens"]["min_members"]))
        if from_ens:     # JC-F1: GEFS members where NBM core stops (not backtested; guard passed)
            inp["p_ice_001in"], inp["p_snow_2in"] = ens_is["p_ice_001in"], ens_is["p_snow_2in"]
            inp["icesnow_source"] = f"gefs {ens_is.get('cycle')} n={ens_is.get('n')}"
            missing = []
        inp["warnings"] = warnings_at(raw["evts"], today, night_d)
        inp["nws_products"] = nws_at(raw["evts"], today, night_d)
        inp["storm_grace_last_night"] = bool(storm_grace_last_night) and lead == 1
        inp["programmed"] = night in programmed
        nums = gracecard.night_numbers(q_s, q_06 if q_06 is not None else q_s, inp, coef)
        if q_06 is None:
            nums["number_b"] = None
        da_dt = gracecard.sensitivity_per_k(q_warm, q_cold, coef) if None not in (q_cold, q_warm) else 0.0
        label = "Tonight" if lead == 1 else night_d.strftime("%a %-d %b")
        payload = gracecard.card_payload(label, lead, nums, da_dt, models.sigma_upd_k(lead),
                                         programmed.get(night))
        if lead == 1 and storm_grace_last_night is None:
            payload["continuation"] = "inactive: needs the grace tap"
        if used is not None and lead > 1:
            payload["lead_model"] = used
            if used != models.lead_variants[0]:
                payload["lead_model_note"] = (f"model {models.lead_variants[0]} needs WeatherNext, missing "
                                              f"this run; model {used} used")
        elif used is not None:
            payload["night1_model"] = used
            if used != models.variants[0]:
                need = {"C": "WeatherNext and ECMWF", "S": "WeatherNext and ECMWF",
                        "B": "ECMWF"}.get(models.variants[0], "an input")
                payload["night1_model_note"] = (f"model {models.variants[0]} needs {need}, missing this run; "
                                                f"model {used} used")
            line = wn3_display(raw, night, counted=(used in ("C", "S")))
            if line:
                if line["counted"]:
                    line["text"] += wn3_gap(line["p_pct"], nums["paths"]["cold"], nums["number_a"], others_cold(raw, models, nights, night, inp, coef))
                payload["wn3"] = line
        if from_ens:
            payload["icesnow_n"], payload["icesnow_cycle"] = int(ens_is["n"]), str(ens_is.get("cycle") or "")
        if missing:
            # NBM publishes the 6-hour ice and snow probabilities only to about 48 h: past that
            # the paths are unknown, shown as such, never as zero
            payload["paths_unavailable"] = missing
            if not any(payload["split_pct"].get(k) for k in missing):     # no warning floor counted them
                lab = grace.paths_cfg()["unavailable"]
                payload["paths_note"], payload["paths_note_short"] = lab["label"], lab["short"]
        out.append({"night": night, "lead": lead, "status": "ok", "number_a": nums["number_a"],
                    "model": used if lead == 1 else "pooled lead",
                    "shadow": shadow_q(raw, models, nights, night, lead, used, q_s),
                    "q_s": round(q_s, 4), "q_06": None if q_06 is None else round(q_06, 4),
                    "paths": {k: round(v, 4) for k, v in nums["paths"].items()},
                    "inputs": {k: v for k, v in inp.items() if k != "programmed"}, "payload": payload})
    ok = [n for n in out if n["status"] == "ok"]
    source_line(ok)
    for r in grace.rank_nights([{"night": n["night"], "lead": n["lead"], "number_a": n["number_a"]} for n in ok]):
        nxt = next(n for n in ok if n["night"] == r["night"])
        nxt["payload"]["rank"] = r["rank"]
        nxt["payload"]["night_date"] = r["night"]
    return out


def programmed_nights(kv: dict | None = None) -> dict[str, str]:
    """Programmed graces known from config (confirmed P-Checks); more arrive with 2.5's taps."""
    kv = kv or config.load("kville")
    conf = (kv.get("p_checks") or {}).get("confirmed")
    nights = [conf] if isinstance(conf, str) else (conf or [])
    return {n: "P-Checks (programmed)" for n in nights}


def storm_grace_last_night(today: date, root: Path = Path("ledger")) -> bool | None:
    """True or False from the newest grace outcome for last night that carries a weather
    reason (level 2.5 taps)"""
    from bb import ledger
    last = (today - timedelta(days=1)).isoformat()
    rows = [l for l in ledger.read(root) if l.get("kind") == "outcome_call" and l.get("night") == last
            and l.get("reason") is not None]
    if not rows:
        return None
    newest = max(rows, key=lambda l: l["written_utc"])
    return bool(newest["called"]) and newest["reason"] in ("storm", "ice", "snow")


MODEL_NAMES = {"ecmwf": "ECMWF", "gefs": "GEFS", "nbm_core": "NBM", "nbm_qmd": "NBM", "wn3": "WeatherNext"}


def previous_numbers(now: datetime, root: Path | None = None) -> dict[str, dict]:
    """The night cards of the newest earlier afternoon run (ops/runs/cards/a*/cards_batch.json, archived
    with each run's records)"""
    d = (root or config.ROOT) / "ops" / "runs" / "cards"
    if not d.is_dir():
        return {}
    mine = f"a{now.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"
    for run_dir in sorted((x for x in d.glob("a*") if x.name < mine), reverse=True):
        try:
            batch = json.loads((run_dir / "cards_batch.json").read_text())
        except (OSError, ValueError):
            continue
        out = {}
        for w in batch.get("writes", []):
            c = w.get("data", {})
            p = c.get("payload", {})
            if c.get("card_id", "").startswith("kville/grace/night") and p.get("number_a_pct") is not None:
                out[p.get("night_date") or p.get("night")] = {
                    "pct": p["number_a_pct"], "display": p.get("display_pct", p["number_a_pct"]),
                    "issued_utc": c["issued_utc"], "runs": c.get("model_runs", [])}
        if out:
            return out
    return {}


def changed_line(payload: dict, prev: dict | None, runs: list[dict], points: float) -> str | None:
    """'Up from 30% on Sat's card"""
    if not prev or payload.get("number_a_pct") is None or abs(payload["number_a_pct"] - prev["pct"]) < points - 1e-9:
        return None
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(_tz())
    was = datetime.fromisoformat(prev["issued_utc"].replace("Z", "+00:00")).astimezone(tz)
    head = f"{'Up' if payload['number_a_pct'] > prev['pct'] else 'Down'} from {prev['display']}% on {was:%a}'s card"
    old = {r["model"]: r["cycle_utc"] for r in prev.get("runs", [])}
    newer = [r for r in runs if r["cycle_utc"] > old.get(r["model"], "")]
    if not newer:
        return head + ", with the same model runs."
    names = list(dict.fromkeys(MODEL_NAMES.get(r["model"], r["model"]) for r in newer))
    newest = datetime.fromisoformat(max(r["cycle_utc"] for r in newer).replace("Z", "+00:00")).astimezone(tz)
    said = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    ampm = "am" if newest.hour < 12 else "pm"
    return f"{head}: newer {said} runs (newest {newest:%a %-I} {ampm} ET)."


def night_cards(results: list[dict], raw: dict, slot: str, now: datetime, version: str | None = None,
                arbiter_nights: int | None = None, prev: dict[str, dict] | None = None) -> list[dict]:
    stale_h = config.load("kville")["grace_card"]["stale_hours"]
    runs = model_runs(raw)
    if arbiter_nights is None:
        arbiter_nights = kvtext.learning_nights(readings.read_all())
    out = []
    for n in results:
        payload = kvtext.decorate(n["payload"], arbiter_nights) if n["status"] == "ok" else {"night": n["night"], "night_date": n["night"],
                                                           "lead": n["lead"], "status": "gap",
                                                           "reason": n["reason"]}
        if n["status"] == "ok":
            ch = changed_line(payload, (prev or {}).get(payload.get("night_date")), runs,
                              float(config.load("kville")["grace_card"]["changed_points"]))
            if ch:
                payload = dict(payload, changed=ch)
        out.append(cards.validate_card({
            "card_id": f"kville/grace/night{n['lead']}", "version": cards.CONTRACT_VERSION,
            "issued_utc": cards.utc_text(now), "stale_after_utc": cards.utc_text(now + timedelta(hours=stale_h)),
            "desk_version": version or cards.desk_version(), "writer": slot, "model_runs": runs,
            "payload": payload}))
    out.append(track_card(slot, now, version))
    return out


def track_card(slot: str, now: datetime, version: str | None = None) -> dict:
    """The K-ville tab's track record; day one = the backtest (section 19 trust ramp)."""
    return cards.validate_card({
        "card_id": "kville/track/record", "version": cards.CONTRACT_VERSION,
        "issued_utc": cards.utc_text(now), "stale_after_utc": cards.utc_text(now + timedelta(days=8)),
        "desk_version": version or cards.desk_version(), "writer": slot, "model_runs": [],
        "payload": kvtext.load_track()})


def summary_lines(results: list[dict]) -> list[str]:
    lines = ["night       lead  A%   B%  conf      lead path   rank"]
    for n in results:
        if n["status"] != "ok":
            lines.append(f"{n['night']}  {n['lead']}     gap: {n['reason']}")
            continue
        p = n["payload"]
        b = "-" if p["number_b_pct"] is None else p["number_b_pct"]
        lines.append(f"{n['night']}  {n['lead']}  {p['number_a_pct']:>4} {b:>4}  {p['confidence']:<9} "
                     f"{p['dominant']:<10}  {p.get('rank', '-')}")
    return lines


def run(today: date, slot: str, raw: dict | None = None, models: Models | None = None,
        batch: Path = cards.DEFAULT_BATCH, now: datetime | None = None, version: str | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    raw = raw if raw is not None else fetch(today)
    models = models or Models()
    results = compute(raw, models, programmed_nights(), storm_grace_last_night(today))
    for c in night_cards(results, raw, slot, now, version, prev=previous_numbers(now)):
        cards.add_to_batch(batch, c)
    rec = {"issued": raw["issued"], "issued_utc": cards.utc_text(now), "slot": slot, "nights": results}
    cards.write_json(batch.parent / OUT.name, rec)
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb grace", description="K-ville baseline cards for nights 1-7")
    ap.add_argument("--slot", required=True)
    ap.add_argument("--date", help="issuance date YYYY-MM-DD (default: today, Eastern)")
    ap.add_argument("--batch", type=Path, default=cards.DEFAULT_BATCH)
    args = ap.parse_args(argv)
    from zoneinfo import ZoneInfo
    today = date.fromisoformat(args.date) if args.date else datetime.now(ZoneInfo(_tz())).date()
    rec = run(today, args.slot, batch=args.batch)
    sys.stdout.write(f"bb grace · issued {rec['issued']} {ISSUANCE} ET · {len(rec['nights'])} nights\n")
    sys.stdout.write("\n".join(summary_lines(rec["nights"])) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
