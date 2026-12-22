"""The storm ingredients at a sounding: instability, the cap, wind shear, moisture (step 4 W1).

Product Document section 14: storms need moisture, instability, lift and shear at once. A model sounding gives three
of the four; lift (a front, a sea breeze, an outflow edge) is for the forecaster to name. `bb sounding` prints these.

SI throughout. Heights above ground. Heights and winds between two model levels are read linearly in height.
"""

from __future__ import annotations

import math

T0 = 273.15
RD, CP, G, EPS, LV = 287.04, 1005.7, 9.80665, 0.622, 2.501e6
KAPPA = RD / CP


def _es(t: float) -> float:
    tc = t - T0
    return 611.2 * math.exp(17.67 * tc / (tc + 243.5))


def mixing(td: float, p: float) -> float:
    e = min(_es(td), 0.5 * p)
    return EPS * e / (p - e)


def tv(t: float, r: float) -> float:
    return t * (1 + r / EPS) / (1 + r)


def _lcl(t: float, td: float, p: float) -> tuple[float, float]:
    """Bolton (1980) eq. 15: temperature and pressure of the condensation level."""
    tl = 1 / (1 / (td - 56) + math.log(t / td) / 800) + 56 if t > td else t
    return tl, p * (tl / t) ** (1 / KAPPA)


def _moist_step(t: float, p: float, dp: float) -> float:
    def slope(t, p):
        r = mixing(t, p)
        return (RD * t + LV * r) / (CP + LV * LV * r * EPS / (RD * t * t)) / p
    k1 = slope(t, p)
    k2 = slope(t + k1 * dp / 2, p + dp / 2)
    return t + k2 * dp


def _env(lv: list[dict], p: float) -> tuple[float, float, float] | None:
    """(height, temperature, dew point) at pressure p, linear in ln p between two levels."""
    for a, b in zip(lv, lv[1:]):
        if a["p"] >= p >= b["p"]:
            f = 0.0 if a["p"] == b["p"] else math.log(a["p"] / p) / math.log(a["p"] / b["p"])
            return tuple(a[k] + f * (b[k] - a[k]) for k in ("z", "t", "td"))
    return None


def parcel(lv: list[dict], t: float, td: float, p: float, step: float = 500.0) -> dict:
    """{cape, cin, lcl_m, lfc_m, el_m} of a parcel leaving pressure p with t, td."""
    tl, pl = _lcl(t, td, p)
    r0 = mixing(td, p)
    out = {"cape": 0.0, "cin": 0.0, "lcl_m": None, "lfc_m": None, "el_m": None}
    e = _env(lv, pl)
    out["lcl_m"] = round(e[0], 0) if e else None
    q, tp, prev = p, t, None
    runs: list[dict] = []                       # layers of one sign of buoyancy, bottom up
    while q > lv[-1]["p"]:
        env = _env(lv, q)
        if env is None:
            break
        rp = r0 if q >= pl else mixing(tp, q)
        b = tv(tp, rp) - tv(env[1], mixing(env[2], q))
        if prev is not None:
            de = RD * (b + prev[0]) / 2 * math.log(prev[1] / q)
            if not runs or (de > 0) != (runs[-1]["e"] > 0):
                runs.append({"e": 0.0, "base": prev[2], "top": env[0]})
            runs[-1]["e"] += de
            runs[-1]["top"] = env[0]
        prev = (b, q, env[0])
        nq = q - step
        if nq >= pl:
            tp = t * (nq / p) ** KAPPA
        elif q > pl:
            tp = _moist_step(tl, pl, nq - pl)
        else:
            tp = _moist_step(tp, q, -step)
        q = nq
    ups = [r for r in runs if r["e"] > 0 and (e is None or r["top"] > e[0])]
    if ups:
        best = max(ups, key=lambda r: r["e"])
        i = runs.index(best)
        out |= {"cape": round(sum(r["e"] for r in runs[: i + 1] if r["e"] > 0 and (e is None or r["top"] > e[0])), 0),
                "cin": round(sum(r["e"] for r in runs[:i] if r["e"] < 0), 0) + 0.0,
                "lfc_m": round(max(best["base"], e[0] if e else 0.0), 0), "el_m": round(best["top"], 0)}
    return out


def theta_e(l: dict) -> float:
    """Bolton (1980) eq. 43: which level's air holds the most heat and moisture."""
    r = mixing(l["td"], l["p"])
    tl, _ = _lcl(l["t"], l["td"], l["p"])
    return l["t"] * (1e5 / l["p"]) ** (0.2854 * (1 - 0.28 * r)) * math.exp((3376 / tl - 2.54) * r * (1 + 0.81 * r))


def _at(lv: list[dict], z: float, key: str) -> float | None:
    pts = [l for l in lv if l.get(key) is not None]
    for a, b in zip(pts, pts[1:]):
        if a["z"] <= z <= b["z"]:
            return a[key] + (z - a["z"]) * (b[key] - a[key]) / ((b["z"] - a["z"]) or 1)
    return None


def shear(lv: list[dict], top_m: float) -> float | None:
    u0, v0, u1, v1 = lv[0].get("u"), lv[0].get("v"), _at(lv, top_m, "u"), _at(lv, top_m, "v")
    return None if None in (u0, v0, u1, v1) else round(math.hypot(u1 - u0, v1 - v0), 1)


def levels(snd: dict) -> list[dict]:
    """A parsed BUFKIT sounding (bb.bufkit) as this module's levels."""
    rows = [l for l in snd["levels"] if None not in (l.get("z_m"), l.get("t_k"), l.get("td_k"), l.get("pres_pa"))]
    out = []
    for l in rows:
        d, s = l.get("wdir_deg"), l.get("wspd_ms")
        w = None if None in (d, s) else (-s * math.sin(math.radians(d)), -s * math.cos(math.radians(d)))
        out.append({"z": l["z_m"] - rows[0]["z_m"], "p": l["pres_pa"], "t": l["t_k"], "td": l["td_k"],
                    "u": w and w[0], "v": w and w[1]})
    return out


def ingredients(lv: list[dict], cfg: dict) -> dict | None:
    """lv: levels from the ground up, {z, t, td, p, u, v}. None when the profile is too short or incomplete."""
    lv = [l for l in lv if None not in (l.get("t"), l.get("td"), l.get("p"), l.get("z"))]
    if len(lv) < 5 or lv[-1]["p"] > float(cfg["need_top_pa"]):
        return None
    p0 = lv[0]["p"]
    low = [l for l in lv if l["p"] >= p0 - float(cfg["mixed_layer_pa"])]
    sb = parcel(lv, lv[0]["t"], lv[0]["td"], p0)

    def mean(f):                                # pressure-weighted over the mixed layer
        if len(low) < 2:
            return f(low[0])
        return sum((f(a) + f(b)) / 2 * (a["p"] - b["p"]) for a, b in zip(low, low[1:])) / (low[0]["p"] - low[-1]["p"])
    th, r = mean(lambda l: l["t"] * (1e5 / l["p"]) ** KAPPA), mean(lambda l: mixing(l["td"], l["p"]))
    e = r * p0 / (EPS + r)
    x = math.log(e / 611.2)
    ml = parcel(lv, th * (p0 / 1e5) ** KAPPA, T0 + 243.5 * x / (17.67 - x), p0)
    rich = max((l for l in lv if l["p"] >= p0 - float(cfg["richest_layer_pa"])), key=theta_e)
    mu = parcel(lv, rich["t"], rich["td"], rich["p"])
    t3 = _at(lv, 3000.0, "t")
    a, b = _env(lv, 7e4), _env(lv, 5e4)
    d = {"sbcape": sb["cape"], "mlcape": ml["cape"], "mlcin": ml["cin"],
         "mucape": mu["cape"], "mucin": mu["cin"], "mu_from_m": round(rich["z"], 0), "lcl_m": ml["lcl_m"], "lfc_m": ml["lfc_m"],
         "shear_0_6km_ms": shear(lv, 6000.0), "shear_0_3km_ms": shear(lv, 3000.0),
         "lapse_0_3km": None if t3 is None else round((lv[0]["t"] - t3) / 3.0, 1),
         "lapse_700_500": None if not (a and b) else round((a[1] - b[1]) / ((b[0] - a[0]) / 1000), 1),
         "pwat_m": round(sum((mixing(m["td"], m["p"]) + mixing(n["td"], n["p"])) / 2 * (m["p"] - n["p"])
                             for m, n in zip(lv, lv[1:])) / G / 1000, 4)}
    s = cfg["high_shear_low_cape"]
    d["high_shear_low_cape"] = bool(d["shear_0_6km_ms"] is not None and d["shear_0_6km_ms"] >= float(s["shear_min_ms"])
                                    and float(s["sbcape_min"]) <= d["sbcape"] <= float(s["sbcape_max"]))
    if d["high_shear_low_cape"] and None not in (d["shear_0_3km_ms"], d["lapse_0_3km"], d["lapse_700_500"]):
        k = s["sherbs3"]
        d["sherbs3"] = round(max(0.0, d["shear_0_3km_ms"] / k["shear_ms"]) * max(0.0, d["lapse_0_3km"] / k["lapse_0_3km"])
                             * max(0.0, d["lapse_700_500"] / k["lapse_700_500"]), 2)
    return d
