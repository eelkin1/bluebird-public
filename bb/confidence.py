"""Confidence for a desk event, in code (level 3.5 fix pass part 2, JC-92).

- temperature events: |dp/dT| (members and NBM moved 1 K each way) times the expected update of
  the forecast before the event (config `confidence.sigma_upd_k`, the backtest's measured RMS
  change of the NBM low by lead day, data/backtest/ecall/grace_extras.json);
- every event: half the spread between the model sources behind the baseline (members, NBM, WPC,
  snow members), the sources' own disagreement;
- the two added in quadrature. Lead is to the window's middle; 3 days or more is capped at
  moderate (as K-ville nights 4-7), and a window mostly past the models' reach is low: nobody
  knows yet (section 2 item 8). With one source and no temperature lever there is nothing to
  measure: the label falls back to lead (under a day high, else moderate), flagged in `why`.
"""

from __future__ import annotations

import math
from datetime import datetime

from bb import config

LABELS = (("high", 8.0), ("moderate", 15.0))


def _cfg() -> dict:
    return config.load("events")["confidence"]


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def typical_shift(points: float) -> int:
    """The size of a typical move, rounded for a reader (step 1 F2 1.9): nearest 5 points, at least 5.
    `points` is one standard deviation of the expected change, so the number can move more; "9 points" read
    as a precise limit, and two of the checked cases moved further."""
    return max(5, 5 * math.floor(points / 5 + 0.5))


def label_for(points: float) -> str:
    for name, hi in LABELS:
        if points < hi or (name == "moderate" and points <= hi):
            return name
    return "low"


def sigma_k(lead_days: float, cfg: dict | None = None) -> float:
    tab = {int(k): float(v) for k, v in (cfg or _cfg())["sigma_upd_k"].items()}
    d = min(max(math.ceil(lead_days), min(tab)), max(tab))
    return tab[d]


def past_reach_share(ev_json: dict, base: dict) -> float:
    """Share of the window past the models' reach: all of it for a history basis, the part after
    `snow_split_end_utc` for a split snow window, else none."""
    if base.get("basis") == "history":
        return 1.0
    cut = base.get("snow_split_end_utc")
    if not cut:
        return 0.0
    w = ev_json["window"]
    a, b, c = _t(w["start_utc"]), _t(w["end_utc"]), _t(cut)
    return max(0.0, min(1.0, (b - c) / (b - a)))


def event_confidence(ev_json: dict, base: dict, asked_utc: str, dp_dk: float | None,
                     cfg: dict | None = None) -> dict:
    """{label, points, why} for one event. `base` is bb baseline's event row; dp_dk is the
    team probability's change per kelvin (None when the event has no temperature lever)."""
    cfg = cfg or _cfg()
    w = ev_json["window"]
    mid = _t(w["start_utc"]) + (_t(w["end_utc"]) - _t(w["start_utc"])) / 2
    lead_days = max(0.0, (mid - _t(asked_utc)).total_seconds() / 86400)   # to the window's middle
    past = past_reach_share(ev_json, base)
    if past > float(cfg["past_reach_low_share"]):
        return {"label": "low", "points": None, "lead_days": round(lead_days, 1),
                "why": "most of the window is past what the forecast models can see, so nobody knows yet"}
    temp = 100 * abs(dp_dk) * sigma_k(lead_days, cfg) if dp_dk is not None else 0.0
    srcs = [base.get(k) for k in ("p_raw", "p_nbm", "p_wpc", "p_snow_members_part" if
                                  base.get("p_snow_members_part") is not None else "p_snow_members")]
    srcs = [float(x) for x in srcs if x is not None]
    votes = [v for v in ((base.get("snow_blend") or {}).get("votes") or {}).values() if v is not None]
    if len(votes) > 1 and base.get("p_snow_members_part") is None:
        srcs = [float(base[k]) for k in ("p_raw", "p_nbm", "p_wpc") if base.get(k) is not None]
        srcs += [float(v) for v in votes]
    spread = 100 * (max(srcs) - min(srcs)) / 2 if len(srcs) > 1 else 0.0
    if dp_dk is None and len(srcs) < 2:
        # no measured lever: one source and no temperature sensitivity (a snow total from the
        # members alone). Fallback by lead to the window's middle, flagged as such (JC-92).
        label = "high" if lead_days < 1 else "moderate"
        return {"label": label, "points": None, "lead_days": round(lead_days, 1),
                "why": "one model source and no measured size for its updates, so set by how far "
                       "ahead the window's middle is"}
    points = math.hypot(temp, spread)
    label, why = label_for(points), []
    if temp:
        why.append("how much the temperature forecast usually shifts before then")
    if spread:
        why.append("how far apart the models' own numbers are")
    if lead_days >= float(cfg["moderate_cap_lead_days"]) and label == "high":
        label = "moderate"
        why.append(f"capped at moderate {cfg['moderate_cap_lead_days']:g} or more days out")
    if past > 0 and label == "high":
        label = "moderate"
        why.append("part of the window is past the models' reach")
    return {"label": label, "points": round(points, 1), "shift_pts": typical_shift(points),
            "lead_days": round(lead_days, 1),
            "why": "; ".join(why) or "the sources agree and the forecast has little time to change"}
