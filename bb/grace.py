"""bb grace: the K-ville grace paths, Number A and Number B.

    p_wx(S) = 1 - (1 - p_cold)(1 - p_ice)(1 - p_snow/storm)(1 - p_other)
    Number A = 1 - (1 - p_wx)(1 - p_prog)
    Number B = c * max(0, q_06 - q_S)

p_cold = logistic(a + b * L(q)) is the call model (a, b fitted in level 2.4 segment 4); the
other paths are config mappings (`config/kville.yaml` grace_paths), nothing fitted. Pure
functions; probabilities in 0-1, temperatures in kelvin.
"""

from __future__ import annotations

import math

from bb import config

PATHS = ("cold", "ice", "snow", "nws", "other")
CLIP = (0.01, 0.99)


def paths_cfg() -> dict:
    return config.load("kville")["grace_paths"]


def _check(p: float, name: str) -> float:
    if not 0.0 <= p <= 1.0:
        raise ValueError(f"{name} = {p} is not a probability")
    return float(p)


def logit(p: float) -> float:
    p = min(max(p, CLIP[0]), CLIP[1])
    return math.log(p / (1 - p))


def logistic(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x >= 0 else math.exp(x) / (1.0 + math.exp(x))


def mixture(p_h32: float, p_h31: float, w32: float) -> float:
    """C1 threshold mixture (addendum 3.2): H32 (T < 32.5 F) weight w32, H31 (T < 31.5 F)."""
    _check(p_h32, "p_h32"), _check(p_h31, "p_h31"), _check(w32, "w32")
    if p_h31 > p_h32 + 1e-9:
        raise ValueError("P(below 31.5 F) can't exceed P(below 32.5 F)")
    return w32 * p_h32 + (1 - w32) * p_h31


def p_cold(q: float, a: float, b: float) -> float:
    return logistic(a + b * logit(_check(q, "q")))


def p_ice(prob_ice_001in: float | None, cfg: dict | None = None) -> float:
    """WPC/NBM P(ice >= 0.01 in.) mapped by config (addendum 3.4: nothing to fit, n = 1)."""
    if prob_ice_001in is None:
        return 0.0
    c = (cfg or paths_cfg())["ice"]
    return min(c["cap"], c["scale"] * _check(prob_ice_001in, "prob_ice"))


def p_snow(prob_snow_2in: float | None, warnings: list[str], storm_grace_last_night: bool,
           forecast_high_k: float | None, cfg: dict | None = None) -> float:
    """P(snow > 2 in.), raised to a floor under a storm warning, and the continuation rule:
    the night after a storm-grace night holds the continuation floor until the forecast high
    is back above freezing (an unknown high holds it)."""
    c = (cfg or paths_cfg())["snow"]
    p = 0.0 if prob_snow_2in is None else _check(prob_snow_2in, "prob_snow")
    if any(w in c["storm_warnings"] for w in warnings):
        p = max(p, c["storm_warning_floor"])
    if storm_grace_last_night and (forecast_high_k is None or forecast_high_k <= c["continuation_high_k"]):
        p = max(p, c["continuation_floor"])
    return p


def p_nws(products: list[str], cfg: dict | None = None) -> float:
    """NWS winter products (segment 18): `products` like "WS.A:tomorrow". 0 when a storm
    warning is in effect tonight (the snow path holds that floor), else the floor if any."""
    c = cfg or paths_cfg()
    tonight_warn = any(p.split(":")[0] in {f"{w}.W" for w in c["snow"]["storm_warnings"]} and p.endswith(":tonight")
                       for p in products)
    if tonight_warn or not products:
        return 0.0
    return float(c["nws"]["floor"])


def p_other(prob_wind: float | None, prob_lightning: float | None, cfg: dict | None = None) -> float:
    """Wind (sustained > 35 mph) and lightning (within 6 mi) at the unconfirmed weight."""
    w = (cfg or paths_cfg())["other"]["unconfirmed_weight"]
    pw = 0.0 if prob_wind is None else _check(prob_wind, "prob_wind")
    pl = 0.0 if prob_lightning is None else _check(prob_lightning, "prob_lightning")
    return w * (1 - (1 - pw) * (1 - pl))


def number_a(paths: dict[str, float], programmed: bool) -> dict:
    """Combine the weather paths and the programmed component; name the dominant one."""
    ps = {k: _check(paths.get(k, 0.0), k) for k in PATHS}
    keep = 1.0
    for v in ps.values():
        keep *= 1 - v
    p_wx = 1 - keep
    p_prog = 1.0 if programmed else 0.0
    a = 1 - (1 - p_wx) * (1 - p_prog)
    dominant = "programmed" if programmed else max(PATHS, key=lambda k: ps[k])
    return {"number_a": a, "p_wx": p_wx, "p_prog": p_prog, "paths": ps, "dominant": dominant}


def number_b(q_s: float, q_06: float, cfg: dict | None = None) -> float:
    """E_late (JC-18): c x P(the arbiter first reaches the line between S and 06:00)."""
    c = (cfg or paths_cfg())["number_b"]["c"]
    return c * max(0.0, _check(q_06, "q_06") - _check(q_s, "q_s"))


def frequency_line(p: float) -> str:
    """Number B as a frequency ("about 1 in 5")."""
    if p < 0.05:
        return "less than 1 in 20"
    return f"about 1 in {round(1 / p)}"


# ----- "if nothing has been announced yet" (addendum 3.5; prereg section 8) --------------
def f_announced(t_hours: float, cdf: list[tuple[float, float]]) -> float:
    """F(t) by linear interpolation in a [(hours after 12:00 on the night's date, F)] table."""
    if t_hours <= cdf[0][0]:
        return cdf[0][1]
    for (h0, f0), (h1, f1) in zip(cdf, cdf[1:]):
        if t_hours <= h1:
            return f0 + (f1 - f0) * (t_hours - h0) / (h1 - h0)
    return cdf[-1][1]


def p_not_yet(p: float, f_t: float) -> float:
    """p_t = p(1 - F) / (1 - pF): the odds given nothing has been announced by t."""
    _check(p, "p"), _check(f_t, "F(t)")
    den = 1 - p * f_t
    return 0.0 if den <= 0 else p * (1 - f_t) / den


# ----- confidence and ranking (Product Document §19 Confidence; prereg section 9) ---------
def movement_points(da_dt: float, sigma_upd_k: float, da_do: float, sigma_o_k: float) -> float:
    """Expected movement of Number A in points: sensitivities (per K) times the expected
    temperature update and the offset SD, added in quadrature."""
    return 100 * math.sqrt((da_dt * sigma_upd_k) ** 2 + (da_do * sigma_o_k) ** 2)


def confidence(points: float, lead: int, number_a: float) -> dict:
    label = "high" if points < 8 else ("moderate" if points <= 15 else "low")
    if lead >= 4 and label == "high":
        label = "moderate"                                # nights 4-7 capped at moderate
    return {"label": label, "points": round(points, 1), "coin_flip": 0.45 <= number_a <= 0.55,
            "may_move": label == "low"}


def display_pct(number_a: float, lead: int) -> int:
    """Whole percent; nights 4-7 rounded to the nearest 10 points (§19 item 6)."""
    return int(round(number_a * 10)) * 10 if lead >= 4 else int(round(number_a * 100))


def rank_nights(nights: list[dict]) -> list[dict]:
    """Rank by the displayed Number A; equal displayed numbers share a rank (ties as ties)."""
    shown = sorted(({**n, "shown": display_pct(n["number_a"], n["lead"])} for n in nights),
                   key=lambda n: (-n["shown"], n["night"]))
    rank, prev = 0, None
    for i, n in enumerate(shown):
        if n["shown"] != prev:
            rank, prev = i + 1, n["shown"]
        n["rank"] = rank
    return shown
