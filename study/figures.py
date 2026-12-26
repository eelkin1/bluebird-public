"""Every number a page holds, worked out once per airport. The page shows them, the questions are cut from them, and the trained code
(rival.py) reads the same ones, so that a forecaster never has a number the code lacks."""
import math
import re
from datetime import datetime, timedelta

import numpy as np
from lib import CFG
from places import BY, PLACES

from bb.officiallog import parse_block

IX = {p[0]: i for i, p in enumerate(PLACES)}
MARKS = {"P1": 10, "P2": 25, "P5": 50, "P7": 75, "P9": 90}
RUNS = ("07", "13", "19")
WATER = ("rain", "heavy")
HUMAN = ("nws",)                                                       # what a person at the Weather Service decided
REPORTS = ("now_t", "now_td", "now_wind", "now_error", "t_change", "wet_now", "w_now_east", "w_now_north", "c_now", "c_night")     # what the airport itself reported


# What the first version of the trained code did not read, tested group by group on the development mornings (develop.py). A number's name starts with its group's.
GROUPS = {"w_": "wind, forecast and reported", "d_": "how far apart the models stand", "c_": "cloud, forecast and reported", "aifs": "the European AI model", "tr_": "how the last three runs of each model have moved"}


def f(k):
    return (np.asarray(k, dtype=float) - 273.15) * 1.8 + 32


def t_(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def window(kind, d0, d):
    """The question's window: rain 12Z to 00Z, high 12Z to 06Z, low 00Z to 18Z, the Blend's own; and the hour the Blend lists it at."""
    a, b, v = {"rain": (12, 24, 24), "heavy": (12, 24, 24), "high": (12, 30, 24), "low": (0, 18, 12)}[kind]
    return d0 + timedelta(hours=24 * d + a), d0 + timedelta(hours=24 * d + b), d0 + timedelta(hours=24 * d + v)


# ----- the Weather Service's point forecast -------------------------------------------------------
def pfm_part(text, lat, lon):
    best = None
    for b in text.split("$$"):
        m = re.search(r"(\d+\.\d+)N\s+(\d+\.\d+)W", b)
        if m and (best is None or (float(m[1]) - lat) ** 2 + (float(m[2]) + lon) ** 2 < best[0]):
            best = ((float(m[1]) - lat) ** 2 + (float(m[2]) + lon) ** 2, b)
    return best[1] if best and best[0] < .09 else None


def pfm_read(part, now):
    """{(row, valid end UTC): number} for the 12-hourly chance of rain and the highs and lows, read off the UTC rows."""
    out, prev, L = {}, None, part.splitlines()
    for i, ln in enumerate(L):
        if not ln.startswith("UTC "):
            continue
        cols, at = [(m.end(), int(m.group())) for m in re.finditer(r"\d+", ln) if m.start() >= 14], {}
        for end, h in cols:
            if prev is None:
                t = now.replace(minute=0) - timedelta(hours=12)
                while t.hour != h or t < now - timedelta(hours=9):
                    t += timedelta(hours=1)
            else:
                t = prev + timedelta(hours=(h - prev.hour) % 24 or 24)
            at[end], prev = t, t
        for row in L[i + 1:i + 24]:
            if row.startswith(("Date", "UTC")):
                break
            tag = "t" if row.startswith(("Max/Min", "Min/Max")) else "pop" if row.startswith("PoP 12hr") else None
            for m in re.finditer(r"(?<!\S)-?\d+(?!\S)", row[14:]) if tag else []:
                e = next((x for x in (m.end() + 14, m.end() + 13, m.end() + 15) if x in at), None)
                if e:
                    out[tag, at[e]] = float(m.group())
    return out


def point_forecast(raw, st, now):
    _, _, lat, lon, w, _, _ = BY[st]
    part = pfm_part(raw["pfm"].get(w) or "", lat, lon)
    return (pfm_read(part, now), part) if part else ({}, None)


# ----- the ensembles and the Blend ----------------------------------------------------------------
def tabled(raw):
    """Each source's fields as arrays: {(source, kind): (member names, {hour: member x airport})}."""
    if "_t" not in raw:
        raw["_t"] = {}
        for src in ("gefs", "ec", "gefs_prev"):
            for kind in ("rain", "high", "low"):
                K = [k for k in raw[src] if k[0] == kind]
                mem = sorted({k[1] for k in K})
                raw["_t"][src, kind] = {h: np.array([raw[src].get((kind, m, h), np.full(len(PLACES), np.nan)) for m in mem], dtype=float) for h in sorted({k[2] for k in K})}
    return raw["_t"]


def members(raw, src, st, kind, d):
    """Every member's number for the question's window: inches of water, or a high or low in F."""
    T, i, o = tabled(raw)[src, "rain" if kind == "heavy" else kind], IX[st], 12 if src == "gefs_prev" else 0
    if kind in WATER:
        a, b = 24 * d + 12 + o, 24 * d + 24 + o
        if src == "ec":
            v = (T[b][:, i] - T[a][:, i]) * 1000 / 25.4 if a in T and b in T else np.array([])
        else:
            v = (T[a + 6][:, i] + T[b][:, i]) / 25.4 if a + 6 in T and b in T else np.array([])
    else:
        a, b, step = (24 * d + 12 + o, 24 * d + 30 + o, 3 if src == "ec" else 6) if kind == "high" else (24 * d + o, 24 * d + 18 + o, 3 if src == "ec" else 6)
        H = range(a + step, b + 1, step)
        v = f((np.max if kind == "high" else np.min)([T[h][:, i] for h in H], axis=0)) if all(h in T for h in H) else np.array([])
    return v[~np.isnan(v)]


def bulletins(raw, st):
    return {k: parse_block(v["text"][st])["rows"] if v["text"].get(st) else {} for k, v in (raw["blend"] | raw.get("blend_before", {})).items()}


def at(rows, el, valid):
    v = next((v for t, v in rows.get(el) or [] if t_(t) == valid), None)
    return None if v is None or abs(v) >= 900 else float(v)


# ----- the airport's own reports ------------------------------------------------------------------
def known(R, now):
    """Reports of the last 12 hours that were out by the cut-off."""
    return [r for r in R if now - timedelta(hours=12) <= r["t"] <= now - timedelta(minutes=CFG["report_lag_min"]) and r["f"] is not None and r["td"] is not None]


def side(deg, speed) -> tuple:
    """A wind as how hard it blows from the east and from the north: a direction no longer jumps from 360 to 0."""
    if deg is None or speed is None:
        return None, None
    return speed * math.sin(math.radians(deg)), speed * math.cos(math.radians(deg))


def model(T, U, kind, hours):
    """One run's number for a window: `T` temperatures (K) and `U` water (mm) at the window's hours, in F or inches."""
    return float(sum(U(h) for h in hours)) / 25.4 if kind in WATER else float(f((max if kind == "high" else min)(T(h) for h in hours)))


def moves(raw, B, st, kind, a, b, v, c, x) -> dict:
    """How each source's number for this window has moved from run to run: the newest less the one before, and the one before less the one before that."""
    i, out, S = IX[st], {}, {"hrrr": [x.get("hrrr")], "gfs": [x.get("gfs")], "blend": []}
    lo, hi = round((a - c).total_seconds() / 3600) + 1, round((b - c).total_seconds() / 3600)
    for tag, back in (("00", 6), ("-18", 12)):
        H = raw[f"hrrr{tag}"]
        S["hrrr"].append(model(lambda h: H[st, "t"][h + back - 1], lambda h: H[st, "p"][h + back - 1], kind, range(max(lo, 1), hi + 1)) if H and hi + back <= 48 else None)  # noqa: B023
        G = raw[f"gfs{tag}"]
        six = [h for h in range(6, 67, 6) if lo <= h <= hi]
        S["gfs"].append(model(lambda h: G["t", h][i], lambda h: G["p", h][i], kind, six) if G and x.get("gfs") is not None else None)  # noqa: B023
    for run in ("new" if kind in WATER else "07", "01", "-19"):
        S["blend"].append(next((p for s in ("nbs", "nbe") if (p := at(B.get((s, run), {}), "P12", v)) is not None and 0 <= p <= 100), None) if kind in WATER else at(B.get(("nbp", run), {}), "TXNP5", v))
    for n, w in S.items():
        for k in (1, 2):
            out[f"tr_{n}{k}"] = None if w[k - 1] is None or w[k] is None else (w[k - 1] - w[k]) / (100 if n == "blend" and kind in WATER else 1)
    return out


def added(raw, B, st, kind, d, d0, now, x, K) -> dict:
    """The five groups of new numbers for one question."""
    i, (a, b, v), c, out = IX[st], window(kind, d0, d), d0 + timedelta(hours=6), {}
    A, s, e = raw["aifs"], round((a - d0).total_seconds() / 3600), round((b - d0).total_seconds() / 3600)
    H = [h for h in range(s, e + 1, 6) if ("t", h) in A]
    if ("p", e) in A and (s == 0 or ("p", s) in A):
        out["aifs"] = max(0.0, float(A["p", e][i] - A["p", s][i])) / 25.4 if kind in WATER else float(f((max if kind == "high" else min)(A["t", h][i] for h in H)))
        out |= {"aifs_east": -2.237 * float(np.mean([A["u", h][i] for h in H])), "aifs_north": -2.237 * float(np.mean([A["v", h][i] for h in H])), "aifs_cloud": float(np.mean([A["c", h][i] for h in H])) / 100}
    deg, spd = (next((q for p in ("nbs", "nbe") if (q := at(B.get((p, "new"), {}), el, v)) is not None), None) for el in ("WDR", "WSP"))
    out["w_blend_east"], out["w_blend_north"] = side(None if deg is None else deg * 10, spd)
    six = [h for h in range(6, 67, 6) if a <= c + timedelta(hours=h) <= b]
    if x.get("gfs") is not None:
        out |= {"w_gfs_east": -1.944 * float(np.mean([raw["gfs"]["u", h][i] for h in six])), "w_gfs_north": -1.944 * float(np.mean([raw["gfs"]["v", h][i] for h in six]))}
    if K:
        out["w_now_east"], out["w_now_north"] = side(K[-1]["dir"] or 0, K[-1]["s"])
        out["c_now"], N = K[-1]["sky"], [r["sky"] for r in K if r["sky"] is not None]
        out["c_night"] = float(np.mean(N)) if N else None
    S = [q for t, q in B.get(("nbs", "new"), {}).get("SKY") or [] if a < t_(t) <= b and q is not None and 0 <= q <= 100]
    far = at(B.get(("nbe", "new"), {}), "SKY", v)
    out["c_blend"] = float(np.mean(S)) / 100 if len(S) >= 3 else None if far is None else far / 100
    M = [x.get(k) for k in (("blend_new" if kind == "rain" else "blend_any", "gefs_wet", "ec_wet") if kind in WATER else ("blend_07_50", "gefs_50", "ec_50", "gfs", "hrrr"))]
    M += [None if x.get(k) is None else float(x[k] >= .01) for k in ("gfs", "hrrr")] if kind in WATER else []
    M = [q for q in M if q is not None]
    if len(M) >= 3:
        out |= {"d_range": max(M) - min(M), "d_sd": float(np.std(M)), "d_ens": (x.get("ec_wet" if kind in WATER else "ec_50") or 0) - (x.get("gefs_wet" if kind in WATER else "gefs_50") or 0)}
    return out | moves(raw, B, st, kind, a, b, v, c, x)


def numbers(raw, R, st, now) -> dict:
    """{(kind, days ahead): {name: number}} for one airport. `R` is the airport's reports; only those out by the cut-off are read."""
    d0, i, B, (pf, _) = now.replace(hour=0, minute=0), IX[st], bulletins(raw, st), point_forecast(raw, st, now)
    G, H, K, out = raw["gfs"], raw["hrrr"], known(R, now), {}
    c = d0 + timedelta(hours=6)
    here = {}
    if K:
        r, n = K[-1], round((K[-1]["t"] - c).total_seconds() / 3600)
        model = float(f(H[st, "t"][min(max(n - 1, 0), len(H[st, "t"]) - 1)])) if n >= 0 else None
        here = {"now_t": r["f"], "now_td": r["td"], "now_wind": r["s"], "now_error": None if model is None else r["f"] - model, "t_change": r["f"] - K[0]["f"], "wet_now": float(any((x["p"] or 0) > 0 for x in K[-6:]))}
    doy = 2 * math.pi * now.timetuple().tm_yday / 365.25
    where = {"lat": BY[st][2], "lon": BY[st][3], "season_s": math.sin(doy), "season_c": math.cos(doy)}
    for kind, leads in CFG["leads"].items():
        for d in leads:
            a, b, v = window(kind, d0, d)
            x = {**where, "days": d, **here}
            for src in ("gefs", "ec", "gefs_prev"):
                m = members(raw, src, st, kind, d)
                if len(m) >= 20:
                    x |= {f"{src}_wet": float(np.mean(m >= .01)), f"{src}_tenth": float(np.mean(m >= .1)), f"{src}_quarter": float(np.mean(m >= .25)), f"{src}_mean": float(np.mean(m))} if kind in WATER else {f"{src}_{q}": float(np.quantile(m, q / 100)) for q in (10, 50, 90)}
            fh = range(round((a - c).total_seconds() / 3600) + 1, round((b - c).total_seconds() / 3600) + 1)
            if fh[-1] <= 48:
                q = slice(max(fh[0], 1) - 1, fh[-1])
                x["hrrr"] = float(np.sum(H[st, "p"][q])) / 25.4 if kind in WATER else float(f((np.max if kind == "high" else np.min)(H[st, "t"][q])))
            six = [h for h in range(6, 67, 6) if h in fh]
            if fh[-1] <= 72 and len(six) >= 2:
                x["gfs"] = float(sum(G["p", h][i] for h in six)) / 25.4 if kind in WATER else float(f((max if kind == "high" else min)(G["t", h][i] for h in six)))
            if kind == "heavy":
                x |= {f"blend_{n}": float(raw["quarter"][run, d][i]) / 100 for n, run in (("new", 0), ("13", 12), ("19", 18)) if (run, d) in raw["quarter"]} | {"blend_any": out["rain", d]["blend_new"], "blend_water": out["rain", d]["blend_water"]}
            elif kind == "rain":
                x["nws"] = pf["pop", v] / 100 if ("pop", v) in pf else None
                for run in ("new", *RUNS):
                    p = next((p for s in ("nbs", "nbe") if (p := at(B.get((s, run), {}), "P12", v)) is not None and 0 <= p <= 100), None)
                    x[f"blend_{run}"] = None if p is None else p / 100
                q12 = next((q for s in ("nbs", "nbe") if (q := at(B.get((s, "new"), {}), "Q12", v)) is not None), None)
                x["blend_water"] = None if q12 is None else q12 / 100
            else:
                x["nws"] = pf.get(("t", v))
                x["blend_mid_new"], x["blend_sd_new"] = (next((q for s in ("nbs", "nbe") if (q := at(B.get((s, "new"), {}), el, v)) is not None), None) for el in ("TXN", "XND"))
                for run in RUNS:
                    N = B.get(("nbp", run), {})
                    x |= {f"blend_{run}_{q}": at(N, "TXN" + m, v) for m, q in MARKS.items()} | {f"blend_{run}_mean": at(N, "TXNMN", v), f"blend_{run}_sd": at(N, "TXNSD", v)}
            x |= added(raw, B, st, kind, d, d0, now, x, K)
            out[kind, d] = {k: None if n is None or (isinstance(n, float) and math.isnan(n)) else round(float(n), 3) for k, n in x.items()}
    return out
