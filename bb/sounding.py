"""`bb sounding`: model soundings at a station, read in wet-bulb (level 3.4 segments 6-7).

Product Document section 10: "Precipitation type, top-down, in wet-bulb throughout" with fixed
thresholds, and the Bourgouin energy check; Mesoscale tab: every cited profile value (warm
layer's peak, depth and minimum of the near-ground cold layer, saturated layers, inversion
strength) is a `bb sounding` number; Local tab: `bb sounding` for wedge depth.

Part 1 (segment 6): fetch BUFKIT profiles (IEM archive) and the profile diagnostics:
- surface wet-bulb;
- the surface-based cold layer: depth (top where wet-bulb first rises above 0 °C) and minimum;
- the warm nose: the lowest layer aloft with wet-bulb above 0 °C over a sub-freezing surface
  layer: peak wet-bulb, base, top and depth;
- freezing levels (every wet-bulb 0 °C crossing);
- the inversion nearest the ground (the wedge's lid): base, top and strength in temperature.
Heights are metres above the lowest model level. Crossing heights are found linearly in height
between two adjacent model levels (vertical, never across time steps). Wet-bulb comes from the
file (TMWC); where missing it is solved from T, Td and p (psychrometric, iterative).

Part 2 (segment 7): saturated layers and ice aloft, the top-down type, the Bourgouin energy
check (temperature, not wet-bulb, as Bourgouin 2000), whether the two agree, the snow-growth check
(is the strongest upward motion inside the -12 to -18 °C layer?), and the command:

    bb sounding [--point krdu|kbos|khya|kewr] [--models hrrr,rrfs,gfs] [--hours 36] [--every 3] [--case CASE]

Constants the documents fix (section 10, Mesoscale tab) are module constants below, unit-tested;
not built: `--slr` and Open-Meteo pressure levels for IFS (JC-65).
Exit 0: every model answered. Exit 1: gaps. Exit 2: bad arguments.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from datetime import datetime, timedelta, timezone

from bb import bufkit, cards, config, grib, net, output, runmeta, storm, units

T0 = 273.15
RD = 287.04            # J kg-1 K-1
COMMAND = "bb sounding"

# Section 10 / Mesoscale tab, top-down (wet-bulb): fixed by the documents.
ICE_NONE_K = T0 - 7.0          # saturated-layer minimum at or warmer: no ice (0%)
ICE_ALL_K = T0 - 15.0          # at or colder: ice certain (100%)
MELT_NONE_K = T0 + 1.0         # warm-nose peak below this: snow survives
MELT_FULL_K = T0 + 3.0         # above this: complete melting
SLEET_DEPTH_M = 750.0          # after complete melting, sleet needs a surface-based cold layer this deep
SLEET_MIN_K = T0 - 6.0         # ... and its minimum at or colder than this
# Bourgouin (2000) energies, J/kg: fixed by the documents.
B_SNOW_MELT = 2.0
B_SNOW_SFC = 5.6
B_RAIN_SFC = 13.2
B_PL_A, B_PL_B = 66.0, 0.66    # ice pellets if refreezing energy > 66 + 0.66 * melting energy
B_FZ_A, B_FZ_B = 46.0, 0.66    # freezing rain if refreezing energy < 46 + 0.66 * melting energy
DGZ = (T0 - 18.0, T0 - 12.0)   # dendritic growth layer


def _cfg() -> dict:
    return config.load("sounding")


# ----- thermodynamics -------------------------------------------------------------------
def e_sat(t_k: float) -> float:
    """Saturation vapour pressure over water, Pa (Bolton 1980)."""
    tc = t_k - T0
    return 611.2 * math.exp(17.67 * tc / (tc + 243.5))


def wet_bulb(t_k: float, td_k: float, p_pa: float) -> float:
    """Wet-bulb temperature, K, by bisection on the psychrometric equation
    e = e_s(Tw) - gamma * p * (T - Tw), gamma = 6.6e-4 K^-1 (an approximation good to ~0.2 K)."""
    e = e_sat(td_k)
    lo, hi = td_k, t_k
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if e_sat(mid) - 6.6e-4 * p_pa * (t_k - mid) > e:
            hi = mid
        else:
            lo = mid
    return round(0.5 * (lo + hi), 3)


# ----- profile --------------------------------------------------------------------------
def levels_agl(snd: dict, top_m: float) -> list[dict]:
    """Levels with z_agl_m, t_k, tw_k, td_k, p_pa, omega, from the ground up to top_m."""
    lv = [l for l in snd["levels"] if l.get("z_m") is not None and l.get("t_k") is not None]
    if not lv:
        return []
    z0 = lv[0]["z_m"]
    out = []
    for l in lv:
        tw = l.get("tw_k")
        if tw is None and l.get("td_k") is not None and l.get("pres_pa"):
            tw = wet_bulb(l["t_k"], l["td_k"], l["pres_pa"])
        z = round(l["z_m"] - z0, 1)
        if z > top_m:
            break
        out.append({"z": z, "t": l["t_k"], "tw": tw, "td": l.get("td_k"), "p": l.get("pres_pa"),
                    "omega": l.get("omega_pa_s")})
    return out


def _cross(a: dict, b: dict, key: str, value: float = T0) -> float:
    """Height where `key` crosses `value` between levels a and b (linear in height)."""
    va, vb = a[key], b[key]
    if vb == va:
        return a["z"]
    return round(a["z"] + (value - va) * (b["z"] - a["z"]) / (vb - va), 1)


def freezing_levels(lv: list[dict]) -> list[float]:
    out = []
    for a, b in zip(lv, lv[1:]):
        if a["tw"] is None or b["tw"] is None:
            continue
        if (a["tw"] - T0) * (b["tw"] - T0) < 0:
            out.append(_cross(a, b, "tw"))
    return out


def layers(lv: list[dict]) -> list[dict]:
    """The profile cut into alternating warm (wet-bulb above 0 °C) and cold layers, bottom up:
    {kind, base_m, top_m, depth_m, extreme_tw_k (max for warm, min for cold), peak_m}."""
    out: list[dict] = []
    cur = None
    for i, l in enumerate(lv):
        kind = "warm" if l["tw"] > T0 else "cold"
        if cur is None or cur["kind"] != kind:
            base = 0.0 if i == 0 else _cross(lv[i - 1], l, "tw")
            if cur is not None:
                cur["top_m"] = base
            cur = {"kind": kind, "base_m": base, "top_m": None, "extreme_tw_k": l["tw"], "peak_m": l["z"]}
            out.append(cur)
        better = l["tw"] > cur["extreme_tw_k"] if kind == "warm" else l["tw"] < cur["extreme_tw_k"]
        if better:
            cur["extreme_tw_k"], cur["peak_m"] = l["tw"], l["z"]
    if cur is not None:
        cur["top_m"] = lv[-1]["z"]
        cur["reaches_top"] = True
    for x in out:
        x["depth_m"] = round(x["top_m"] - x["base_m"], 1)
        x["extreme_tw_k"] = round(x["extreme_tw_k"], 2)
    return out


def cold_layer(lv: list[dict]) -> dict:
    """The surface-based layer with wet-bulb at or below 0 °C (depth 0 if the ground is above)."""
    ls = layers(lv)
    if not ls or ls[0]["kind"] != "cold":
        return {"depth_m": 0.0, "min_tw_k": None}
    c = ls[0]
    return {"depth_m": c["depth_m"], "min_tw_k": c["extreme_tw_k"]} | ({"reaches_top": True} if c.get("reaches_top") else {})


def warm_nose(lv: list[dict]) -> dict | None:
    """The lowest warm layer with a cold layer beneath it (melting aloft), and that cold layer
    (where melted drops can refreeze): its base, depth and minimum wet-bulb. A thin warm layer
    at the ground under the cold layer is allowed (the refreeze layer's base is then above 0)."""
    ls = layers(lv)
    for i, x in enumerate(ls):
        if x["kind"] == "warm" and i > 0 and not x.get("reaches_top"):
            below = ls[i - 1]
            return {"max_tw_k": x["extreme_tw_k"], "peak_m": x["peak_m"], "base_m": x["base_m"],
                    "top_m": x["top_m"], "depth_m": x["depth_m"],
                    "max_t_k": round(max(l["t"] for l in lv if x["base_m"] <= l["z"] <= x["top_m"]), 2),
                    "refreeze_layer": {"base_m": below["base_m"], "top_m": below["top_m"],
                                       "depth_m": below["depth_m"], "min_tw_k": below["extreme_tw_k"]}}
    return None


def inversion(lv: list[dict]) -> dict | None:
    """The lowest layer where temperature rises with height: base, top, strength (K)."""
    for i in range(len(lv) - 1):
        if lv[i + 1]["t"] > lv[i]["t"]:
            j = i + 1
            while j + 1 < len(lv) and lv[j + 1]["t"] > lv[j]["t"]:
                j += 1
            return {"base_m": lv[i]["z"], "top_m": lv[j]["z"],
                    "strength_k": round(lv[j]["t"] - lv[i]["t"], 2)}
    return None


# ----- part 2: clouds, type, energy ----------------------------------------------------
def rh(l: dict) -> float | None:
    return None if l.get("td") is None else e_sat(l["td"]) / e_sat(l["t"])


def saturated(lv: list[dict], cfg: dict) -> list[dict]:
    """Contiguous saturated layers (RH >= saturated_rh): base, top, minimum temperature."""
    out, cur = [], None
    for l in lv:
        r = rh(l)
        if r is not None and r >= float(cfg["saturated_rh"]):
            if cur is None:
                cur = {"base_m": l["z"], "top_m": l["z"], "min_t_k": l["t"]}
                out.append(cur)
            cur["top_m"], cur["min_t_k"] = l["z"], min(cur["min_t_k"], l["t"])
        else:
            cur = None
    for x in out:
        x["min_t_k"] = round(x["min_t_k"], 2)
    return out


def p_ice(min_t_k: float | None) -> float | None:
    """Section 10: 0 at a saturated-layer minimum of -7 °C or warmer, 1 at -15 °C or colder."""
    if min_t_k is None:
        return None
    return round(min(1.0, max(0.0, (ICE_NONE_K - min_t_k) / (ICE_NONE_K - ICE_ALL_K))), 2)


def top_down(d: dict, cfg: dict) -> str:
    """Section 10 / Mesoscale tab steps 1-4, in wet-bulb."""
    sat = d.get("saturated_layers") or []
    if not sat:
        return "none (no saturated layer)"
    sfc_cold = d["sfc_tw_k"] <= T0
    if (d.get("p_ice") or 0) < 0.5:
        return "freezing drizzle" if sfc_cold else "drizzle"
    wn = d.get("warm_nose")
    if wn is None:
        if sfc_cold:
            return "snow"
        warm = d["layers"][0]["extreme_tw_k"]          # a warm layer touching the ground
        return "snow" if warm < MELT_NONE_K else ("rain/snow mix" if warm <= MELT_FULL_K else "rain")
    peak, rf = wn["max_tw_k"], wn["refreeze_layer"]
    if peak < MELT_NONE_K:
        return "snow" if sfc_cold else "rain/snow mix"
    if peak <= MELT_FULL_K:                              # partial melting
        if rf["depth_m"] >= float(cfg["meaningful_cold_m"]):
            return "sleet"
        return "freezing rain" if sfc_cold else "rain"
    based = rf["base_m"] <= float(cfg["surface_based_max_m"])
    if based and rf["depth_m"] >= SLEET_DEPTH_M and rf["min_tw_k"] <= SLEET_MIN_K:
        return "sleet"
    return "freezing rain" if sfc_cold else "rain"


def energies(lv: list[dict]) -> list[dict]:
    """Bourgouin areas: layers of temperature above / below 0 °C, bottom up, each with its
    energy Rd * sum(mean(T - T0) * ln(p_bottom / p_top)) in J/kg (positive warm, negative cold)."""
    pts = [l for l in lv if l.get("p")]
    out: list[dict] = []

    def add(kind, e):
        if out and out[-1]["kind"] == kind:
            out[-1]["energy"] += e
        else:
            out.append({"kind": kind, "energy": e})
    for a, b in zip(pts, pts[1:]):
        ta, tb = a["t"] - T0, b["t"] - T0
        if ta * tb < 0:                                   # split at the crossing (linear in ln p)
            f = ta / (ta - tb)
            lnp = math.log(a["p"]) + f * (math.log(b["p"]) - math.log(a["p"]))
            add("warm" if ta > 0 else "cold", RD * (ta / 2) * (math.log(a["p"]) - lnp))
            add("warm" if tb > 0 else "cold", RD * (tb / 2) * (lnp - math.log(b["p"])))
        else:
            add("warm" if (ta + tb) > 0 else "cold", RD * ((ta + tb) / 2) * math.log(a["p"] / b["p"]))
    for x in out:
        x["energy"] = round(x["energy"], 1)
    return out


def bourgouin(lv: list[dict]) -> dict:
    """Bourgouin (2000) with the documents' constants. Uses the lowest three layers."""
    ls = energies(lv)
    sfc_warm = ls and ls[0]["kind"] == "warm"
    res = {"layers": ls}
    if not ls:
        return res | {"type": "unknown"}
    if sfc_warm and len(ls) <= 2:                        # warm only at the ground
        pa = ls[0]["energy"]
        t = "snow" if pa < B_SNOW_SFC else ("rain" if pa > B_RAIN_SFC else "rain/snow mix")
        return res | {"surface_energy": pa, "type": t}
    if not sfc_warm and len(ls) == 1:
        return res | {"type": "snow"}
    if not sfc_warm:                                     # cold below, warm aloft (then cold)
        re, me = -ls[0]["energy"], ls[1]["energy"]
        if me < B_SNOW_MELT:
            return res | {"melting_energy": me, "refreezing_energy": re, "type": "snow"}
        if re > B_PL_A + B_PL_B * me:
            t = "sleet"
        elif re < B_FZ_A + B_FZ_B * me:
            t = "freezing rain"
        else:
            t = "freezing rain/sleet mix"
        return res | {"melting_energy": me, "refreezing_energy": re, "type": t}
    # warm at the ground, cold above it, warm aloft: melting aloft, refreeze, then the surface layer
    pa, re, me = ls[0]["energy"], -ls[1]["energy"], ls[2]["energy"]
    if me < B_SNOW_MELT:
        t = "snow" if pa < B_SNOW_SFC else ("rain" if pa > B_RAIN_SFC else "rain/snow mix")
    elif re > B_PL_A + B_PL_B * me:
        t = "sleet" if pa < B_SNOW_SFC else "rain/sleet mix"
    else:
        t = "rain"
    return res | {"surface_energy": pa, "melting_energy": me, "refreezing_energy": re, "type": t}


def _family(t: str) -> str:
    return {"freezing rain/sleet mix": "mix", "rain/snow mix": "mix", "rain/sleet mix": "mix",
            "freezing drizzle": "freezing rain", "drizzle": "rain"}.get(t, t)


def growth(lv: list[dict]) -> dict | None:
    """Snow growth: is the strongest upward motion (most negative omega) inside -12 to -18 °C?"""
    up = [l for l in lv if l.get("omega") is not None and l["omega"] < 0]
    if not up:
        return None
    s = min(up, key=lambda l: l["omega"])
    return {"max_lift_m": s["z"], "max_lift_t_k": round(s["t"], 2), "omega_pa_s": s["omega"],
            "in_dgz": DGZ[0] <= s["t"] <= DGZ[1]}


def diagnose(snd: dict, top_m: float | None = None) -> dict:
    cfg = _cfg()
    top_m = float(cfg["top_m"]) if top_m is None else top_m
    lv = levels_agl(snd, top_m)
    if not lv or any(l["tw"] is None for l in lv):
        return {"valid_utc": _text(snd["valid_utc"]), "fhour": snd["fhour"], "gap": "profile incomplete"}
    full = levels_agl(snd, float(cfg.get("profile_top_m", top_m)))
    sat = saturated(full, cfg)
    d = {"valid_utc": _text(snd["valid_utc"]), "fhour": snd["fhour"],
         "sfc_t_k": round(lv[0]["t"], 2), "sfc_tw_k": round(lv[0]["tw"], 2),
         "cold_layer": cold_layer(lv), "warm_nose": warm_nose(lv),
         "layers": layers(lv),
         "freezing_levels_m": freezing_levels(lv), "inversion": inversion(lv),
         "saturated_layers": sat,
         "cloud_top_m": sat[-1]["top_m"] if sat else None,
         "sat_min_t_k": min((x["min_t_k"] for x in sat), default=None),
         "growth": growth(full)}
    d["storm"] = storm.ingredients(storm.levels(snd), cfg["storm"])      # step 4 W1
    d["p_ice"] = p_ice(d["sat_min_t_k"])
    d["top_down"] = top_down(d, cfg)
    d["bourgouin"] = bourgouin(lv) if sat else {"type": "none (no saturated layer)", "layers": energies(lv)}
    d["agree"] = _family(d["top_down"]) == _family(d["bourgouin"]["type"]) if d["sat_min_t_k"] is not None else None
    return d


def _text(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----- fetching -------------------------------------------------------------------------
def stations(models: dict | None = None) -> list[str]:
    """Stations with BUFKIT profiles (level 4.4b"""
    bk = (models or config.load("models"))["bufkit"]
    return list(bk.get("stations") or [bk["station"]])


def file_for(model: str, station: str, models: dict | None = None) -> str:
    """IEM names every station's file the same way (hrrr_kbos.buf, gfs3_kbos.buf): the default
    station's file name with the station swapped."""
    bk = (models or config.load("models"))["bufkit"]
    return bk["files"][model].replace(bk["station"], station)


def url(model: str, cycle: datetime, models: dict | None = None, station: str | None = None) -> str:
    bk = (models or config.load("models"))["bufkit"]
    path = bk["path"].format(yyyy=f"{cycle:%Y}", mm=f"{cycle:%m}", dd=f"{cycle:%d}", hh=f"{cycle:%H}",
                             model=model, file=file_for(model, station or bk["station"], models))
    return f"{bk['base']}/{path}"


def fetch(model: str, now: datetime, getter=grib.http_get, station: str | None = None) -> tuple[datetime, dict]:
    """Newest cycle of `model` whose BUFKIT file exists (within cycle_back_h), parsed."""
    base = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    last = None
    for back in range(int(_cfg()["cycle_back_h"]) + 1):
        cyc = base - timedelta(hours=back)
        try:
            text = getter(url(model, cyc, station=station), None).decode("latin-1")
        except (net.Throttled, net.BudgetSpent):
            raise
        except OSError as e:
            last = e
            continue
        return cyc, bufkit.parse(text)
    raise LookupError(f"{model}: no BUFKIT file in the last {_cfg()['cycle_back_h']} h ({last})")


# ----- the command ----------------------------------------------------------------------
def pick(soundings: list[dict], now: datetime, hours: float, every: int) -> list[dict]:
    end = now + timedelta(hours=hours)
    return [s for s in soundings if now - timedelta(hours=1) <= s["valid_utc"] <= end
            and s["valid_utc"].hour % every == 0]


def gather(models: list[str], now: datetime, hours: float, every: int,
           getter=grib.http_get, station: str | None = None) -> tuple[dict, list[str]]:
    station = station or config.load("models")["bufkit"]["station"]
    out: dict = {"station": station, "models": {}}
    gaps: list[str] = []
    for m in models:
        try:
            cyc, d = fetch(m, now, getter, station)
        except (LookupError, ValueError, net.Throttled, net.BudgetSpent) as e:
            gaps.append(f"{m}: {e}"[:160])
            continue
        rows = [diagnose(s) for s in pick(d["soundings"], now, hours, every)]
        if not rows:
            gaps.append(f"{m} {cyc:%d %H}Z: no sounding in the next {hours:g} h")
        out["models"][m] = {"cycle_utc": _text(cyc), "soundings": rows}
    return out, gaps


def _deg(k: float | None) -> str:
    return "—" if k is None else units.render(k, "temperature")


def storm_lines(info: dict) -> list[str]:
    """The storm ingredients, for a model where any time shown has some (step 4 W1)."""
    lo = float(_cfg()["storm"]["show_cape_min"])
    ok = [(r, r["storm"]) for r in info["soundings"] if r.get("storm")]
    more = float(_cfg()["storm"]["show_raised_min"])

    def raised(s):          # fuel that starts above a cool surface: neither of the other two sees it
        return s["mu_from_m"] > 0 and s["mucape"] >= max(s["mlcape"], s["sbcape"]) + more
    up = any(raised(s) for _, s in ok)
    if not up and not any(s["mlcape"] >= lo or s["high_shear_low_cape"] for _, s in ok):
        return []
    rows = [[r["valid_utc"][5:13].replace("T", " "), f"{s['mlcape']:.0f}", f"{s['sbcape']:.0f}",
             f"{s['mlcin']:.0f}" if s["lfc_m"] is not None else "no rise",
             "—" if s["shear_0_6km_ms"] is None else units.render(s["shear_0_6km_ms"], "speed"),
             units.render(s["pwat_m"], "length"),
             "" if s.get("sherbs3") is None else f"{s['sherbs3']:.1f}"]
            + ([f"{s['mucape']:.0f} from {units.render(s['mu_from_m'], 'height')}" if raised(s) else ""] if up else []) for r, s in ok]
    return ["  storm ingredients (energy in J/kg: fuel from the mixed low levels and from the ground; the cap to break; "
            "wind change up to 6 km; water in the column; SHERBS3 only for strong shear with little fuel, 1 or more is a warning"
            + ("; raised fuel starts above a cool surface, so storms can form over stable air at the ground" if up else "") + "):"] \
        + ["  " + x for x in output.table(["UTC", "fuel", "ground fuel", "cap", "shear", "water", "SHERBS3"]
                                         + (["raised fuel"] if up else []), rows)]


def lines_for(d: dict) -> list[str]:
    out = [f"Soundings at {d['station'].upper()} (wet-bulb; type assumes precipitation falls; heights above ground)"]
    if d.get("note"):
        out.append(d["note"])
    for m, info in d["models"].items():
        out.append(f"{m} {info['cycle_utc'][5:13].replace('T', ' ')}Z:")
        rows = []
        for r in info["soundings"]:
            if r.get("gap"):
                rows.append([r["valid_utc"][5:13].replace("T", " "), r["gap"], "", "", "", "", ""])
                continue
            wn = r["warm_nose"]
            rf = wn["refreeze_layer"] if wn else None
            cold = rf or r["cold_layer"]
            rows.append([r["valid_utc"][5:13].replace("T", " "), _deg(r["sfc_tw_k"]),
                         f"{_deg(wn['max_tw_k'])} at {units.render(wn['peak_m'], 'height')}" if wn else "none",
                         f"{units.render(cold['depth_m'], 'height')} / {_deg(cold['min_tw_k'])}" if cold.get("min_tw_k") else "none",
                         "—" if r["p_ice"] is None else f"{round(100 * r['p_ice'])}%",
                         r["top_down"], r["bourgouin"]["type"] + ("" if r["agree"] in (True, None) else " (differs)")])
        out += ["  " + x for x in output.table(["UTC", "sfc Tw", "warm nose", "cold layer / min", "ice", "top-down", "Bourgouin"], rows)]
        out += storm_lines(info)
    return out


def run(models: list[str], hours: float, every: int, case_id: str = "scratch",
        now: datetime | None = None, getter=grib.http_get, station: str | None = None,
        note: str | None = None) -> tuple[int, str]:
    now = now or datetime.now(timezone.utc)
    data, gaps = gather(models, now, hours, every, getter, station)
    data["checked_utc"] = cards.utc_text(now)
    if note:
        data["note"] = note
    rec = output.Record(COMMAND, "IEM BUFKIT model soundings", datetime.now(timezone.utc), data,
                        runmeta.current(), gaps=gaps)
    _, text = output.emit(rec, case_id, lines_for(data))
    return (0 if not gaps else 1), text


def main(argv: list[str] | None = None) -> int:
    cfg = _cfg()
    ap = argparse.ArgumentParser(prog="bb sounding")
    ap.add_argument("--point", "--place", dest="point", default=None)
    ap.add_argument("--models", default=",".join(cfg["models"]))
    ap.add_argument("--hours", type=float, default=float(cfg["hours"]))
    ap.add_argument("--every", type=int, default=int(cfg["every_h"]))
    ap.add_argument("--case", default=None)
    a = ap.parse_args(argv)
    case = a.case or os.environ.get("BLUEBIRD_CASE") or "scratch"
    station, note = a.point, None
    if station is None or station.lower() not in stations():
        from bb import anyplace
        try:
            p = anyplace.resolve(station, case) if (station or anyplace.case_default(case)) else None
        except anyplace.PlaceError as e:
            print(f"bb sounding: {e}", file=sys.stderr)
            return 2
        if p is None:
            station = config.load("models")["bufkit"]["station"]
        elif p.get("key") in stations():
            station = p["key"]
        else:
            near = anyplace.nearest_bufkit(float(p["lat"]), float(p["lon"]))
            if not near:
                print(f"bb sounding: no station with model soundings within 120 km of {p['name']}",
                      file=sys.stderr)
                return 2
            station = near["station"]
            note = f"nearest sounding site to {p['name']}: {station.upper()}, {near['km']:.0f} km away"
    station = station.lower()
    models = [m.strip() for m in a.models.split(",") if m.strip()]
    bad = [m for m in models if m not in config.load("models")["bufkit"]["files"]]
    if bad or not models:
        print(f"bb sounding: unknown model(s) {', '.join(bad) or '(none)'}; known: "
              f"{', '.join(config.load('models')['bufkit']['files'])}", file=sys.stderr)
        return 2
    if not (0 < a.hours <= 84 and a.every in (1, 2, 3, 6)):
        print("bb sounding: --hours 1-84, --every 1, 2, 3 or 6", file=sys.stderr)
        return 2
    try:
        code, text = run(models, a.hours, a.every, case, station=station, note=note)
    except (output.OutputError, OSError) as e:
        print(f"bb sounding: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return code
if __name__ == "__main__":
    sys.exit(main())
