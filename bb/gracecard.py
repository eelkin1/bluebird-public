"""The live `bb grace` path: q from raw guidance rows, Number A and B, confidence, ranking,
and the K-ville card payload (level 2.4 segment 10).

R6: the live numbers come from the same functions the backtest scored. `live_q` evaluates 2.3
model A on feature rows built by `btnbm.features` / `btens.features` / `btfit.table` from raw
rows in the backtest's long format, so a live fetch only has to produce those rows. The call
model's coefficients and Delta come from `data/backtest/ecall/callmodel.json`.
"""

from __future__ import annotations

import json
import math

import numpy as np

from bb import backtest, btens, btfit, btnbm, btq, btscore, config, grace


def callmodel_coefficients() -> dict:
    cm = json.loads((config.ROOT / config.load("backtest")["ecall"]["out_dir"] / "callmodel.json").read_text())
    return {"a": cm["fit"]["a"], "b": cm["fit"]["b"], "delta_h": int(cm["delta"]["chosen"])}


def live_q(model: btfit.Model, nbm_raw: list[dict], ens_raw: list[dict], obs: dict, nights: dict,
           night: str, issuance: str, spec: str = "shift_start", spread: bool = True,
           shift_k: float = 0.0, variant: str = "A", wn3: dict | None = None) -> float | None:
    """The night-1 model's (`variant`: A, or B with ECMWF) probability for one night through the backtest's own feature code.
    `spread` averages over the app offset (sd from btq.spread_sd_k); `shift_k` moves every
    temperature line (used for the confidence sensitivity)."""
    cfg = btq.cfg_at(spec)
    names = btfit.inputs(variant, issuance)
    base = btscore.moved(backtest.lines_k(), shift_k)
    nodes = btq.nodes(cfg) if spread else [(0.0, 1.0)]
    total = 0.0
    for delta, wt in nodes:
        lines = btscore.moved(base, -delta)
        rows = [r for r in btfit.table(cfg, nbm_rows=btnbm.features(nbm_raw, cfg, lines=lines),
                                       ens_rows=btens.features(ens_raw, cfg, lines=lines), obs=obs,
                                       line_k=lines["h32"], nights=nights)
                if r["night"] == night and r["issuance"] == issuance]
        if "wn3" in names:     # model C (JC-90): x_wn3 from the live WN3 record, at these lines
            from bb import btwn3
            rows = btwn3.add_wn3(rows, wn3 or {}, lines, bcfg=cfg)
        if not rows or any(rows[0].get(k) is None for k in btfit.columns(names, "s")):
            return None
        total += wt * float(model.predict(btfit.matrix(rows, names, "s"))[0])
    return total


def night_numbers(q_s: float, q_06: float, inputs: dict, coef: dict, gp: dict | None = None) -> dict:
    """Number A (with split), Number B and the paths, from q and the non-cold inputs."""
    gp = gp or grace.paths_cfg()
    paths = {"cold": cold_path(q_s, coef),
             "ice": grace.p_ice(inputs.get("p_ice_001in"), gp),
             "snow": grace.p_snow(inputs.get("p_snow_2in"), inputs.get("warnings", []),
                                  inputs.get("storm_grace_last_night", False), inputs.get("forecast_high_k"), gp),
             "nws": grace.p_nws(inputs.get("nws_products", []), gp),
             "other": grace.p_other(inputs.get("p_wind"), inputs.get("p_lightning"), gp)}
    a = grace.number_a(paths, programmed=bool(inputs.get("programmed")))
    b = min(grace.number_b(q_s, max(q_06, q_s), gp), 1.0 - a["number_a"])
    return {**a, "number_b": b}


IDENTITY = {"a": 0.0, "b": 1.0, "identity": True}


def cold_path(q: float, coef: dict) -> float:
    """p_cold from q"""
    return float(q) if coef.get("identity") else grace.p_cold(q, coef["a"], coef["b"])


def sensitivity_per_k(q_s_warmer: float, q_s_colder: float, coef: dict) -> float:
    """|dA/dT| per K, centred"""
    return abs(cold_path(q_s_colder, coef) - cold_path(q_s_warmer, coef)) / 2


def card_payload(night_label: str, lead: int, nums: dict, da_dt: float, sigma_upd_k: float,
                 programmed_note: str | None = None) -> dict:
    gp = grace.paths_cfg()
    sigma_o = btq.spread_sd_k()
    pts = grace.movement_points(da_dt, sigma_upd_k, da_dt, sigma_o)
    conf = grace.confidence(pts, lead, nums["number_a"])
    pct = grace.display_pct(nums["number_a"], lead)
    nb = nums["number_b"]
    split = {k: round(100 * v) for k, v in nums["paths"].items() if v >= 0.005}
    payload = {
        "night": night_label, "lead": lead, "number_a_pct": pct, "split_pct": split,
        "dominant": nums["dominant"], "programmed": programmed_note,
        "number_b_pct": None if nb is None else round(100 * nb),
        "number_b_line": None,
        "number_b_title": None if nb is None else "chance of a late call after a night check",
        "number_b_note": None if nb is None else gp["number_b"]["label"],
        "confidence": conf["label"], "movement_points": conf["points"],
        "coin_flip": conf["coin_flip"], "may_move": conf["may_move"],
        "threshold_copy": config.load("kville")["threshold"]["card_copy"],
        "standing_fact": "Grace has never been ended early in the last two seasons.",
    }
    if nums["paths"].get("nws", 0) > 0:
        payload["nws_note"] = gp["nws"]["label"]
    if nums["dominant"] == "other":
        payload["unconfirmed"] = gp["other"]["label"]
    return payload
