"""V7 The Storm Table: group the ensemble members' storm tracks into two to four ways a storm could go, with odds.

    storms(pulled)            -> the storms that come near the place in the next days, soonest first
    camps(storm)              -> the ways it could go: who is in each, its share of the futures, its middle track

Each member is described by where its storm passes the place: how far to the left (inland) or right (seaward) of the storm's own
heading it leaves the place, and when. Those two decide most of what a storm does to a town. Members are grouped by weighted
k-means on the two, two to four groups, and the count is the one that separates them best (silhouette). Members whose storm
never comes near are a way of their own. Every centre (European, American, Canadian) has one equal vote, so a share is a
share of futures, not of members, and it is what the models say: it is not corrected from past storms.
"""

from __future__ import annotations

import math

import numpy as np

from bb import stormtrack
from bb.stormtrack import km


def weights(fams: dict) -> dict[tuple[str, str], float]:
    """One equal vote a centre, shared by its members."""
    return {(f, m): 1.0 / len(fams) / len(v["members"]) for f, v in fams.items() for m in v["members"]}


def passing(track: list, lat: float, lon: float) -> dict:
    """Where a track passes a place: {km, side km (+ right of its heading), hour, step index, pressure}, at the nearest point
    of the lines joined between its fixes. The hour is that of the nearest fix: nothing is read between steps."""
    cos = math.cos(math.radians(lat))
    xy = [((lo - lon) * stormtrack.KM * cos, (la - lat) * stormtrack.KM) for _, la, lo, _ in track]
    best = None
    for i in range(len(xy) - 1):
        (x0, y0), (x1, y1) = xy[i], xy[i + 1]
        dx, dy = x1 - x0, y1 - y0
        q = dx * dx + dy * dy
        u = 0.0 if q == 0 else min(1.0, max(0.0, -(x0 * dx + y0 * dy) / q))
        x, y = x0 + u * dx, y0 + u * dy
        d = math.hypot(x, y)
        if best is None or d < best["km"]:
            k = i if u < 0.5 else i + 1
            # the heading over the fixes around the pass, so one wobble doesn't flip the side
            a, b = xy[max(0, i - 1)], xy[min(len(xy) - 1, i + 2)]
            hx, hy = b[0] - a[0], b[1] - a[1]
            side = 1 if (hx * y - hy * x) < 0 else -1       # the track lies to the right of the place, looking along it
            best = {"km": d, "x": x, "y": y, "side": side * d, "h": track[k][0] - 0.0, "u": u, "i": k, "pa": track[k][3],
                    "at": track[i][0] + u * (track[i + 1][0] - track[i][0])}
    return best


# ----- which storm -------------------------------------------------------------------------------------------
def _cfg() -> dict:
    return stormtrack.cfg()["camps"]


def valid_h(fams: dict) -> dict[str, float]:
    """Hours to add to each centre's forecast hours so all count from the oldest run (the runs may differ)."""
    from bb import cards
    t = {f: cards.parse_utc(v["init_utc"], "init") for f, v in fams.items()}
    base = min(t.values())
    return {f: (x - base).total_seconds() / 3600 for f, x in t.items()}


def _passes(pulled: dict) -> dict[tuple[str, str], list[dict]]:
    """{member: every track's passing} on the shared clock, for tracks that come within `reach_km` of the place."""
    fams, add = pulled["families"], valid_h(pulled["families"])
    out = {}
    for f, v in fams.items():
        for m, ks in v["members"].items():
            got = []
            for k in ks:
                p = passing(k, pulled["lat"], pulled["lon"])
                if p and p["km"] <= _cfg()["reach_km"]:
                    got.append(p | {"h": p["h"] + add[f], "track": [[x[0] + add[f], *x[1:]] for x in k]})
            out[(f, m)] = got
    return out


def match(passes: list[dict], h0: float, mid: float | None, c: dict) -> dict | None:
    """The pass that belongs to a storm centred on hour `h0` (and `mid` km to the side, once known), or None."""
    near = [(abs(p["h"] - h0) / c["hour_scale"] + (p["km"] / c["near_km"] if mid is None else abs(p["side"] - mid) / c["side_scale_km"]), i)
            for i, p in enumerate(passes) if abs(p["h"] - h0) <= c["window_h"]]
    return passes[min(near)[1]] if near else None


def storms(pulled: dict, first_h: float = 0.0) -> list[dict]:
    """The storms near the place, soonest first: [{hour, share, members: {member: its passing}, away: [members], w}].
    A storm is a time when at least `share` of the futures have a centre within `near_km`; each member then gives the one track
    that passes closest to where and when most of the others do."""
    c, w, ps = _cfg(), weights(pulled["families"]), _passes(pulled)
    step = 6
    last = max((x[0] for v in ps.values() for p in v for x in p["track"]), default=0)
    hours = np.arange(math.ceil(first_h / step) * step, last + 1, step)
    here = np.zeros(len(hours))
    for m, v in ps.items():
        on = np.zeros(len(hours), bool)
        for p in v:
            for h, la, lo, _ in p["track"]:
                if km(la, lo, pulled["lat"], pulled["lon"]) <= c["near_km"]:
                    on |= hours == h
        here += w[m] * on
    left, out = here.copy(), []
    while len(left) and left.max() >= c["share"]:
        top = left.max()
        tied = np.flatnonzero(left >= top - 0.02)      # only the first stretch of them, no longer than one storm: other storms can tie with it
        tied = tied[(np.cumsum(np.diff(tied, prepend=tied[0]) > 1) == 0) & (hours[tied] <= hours[tied[0]] + c["window_h"])]
        peak = h0 = float(np.mean(hours[tied]))
        h0, got = _settle(ps, w, h0, c)
        if got and sum(w[m] for m in got) >= c["share"]:
            out.append(_storm(h0, got, ps, w))
        left[(np.abs(hours - h0) <= c["window_h"]) | (np.abs(hours - peak) <= c["window_h"])] = 0
    return _own(sorted(out, key=lambda s: s["hour"]), ps, w, c)


def _settle(ps: dict, w: dict, h0: float, c: dict) -> tuple[float, dict]:
    """(hour, {member: its pass}): the pass most members share near hour `h0`."""
    got: dict = {}
    for _ in range(3):
        mid = (np.average([p["side"] for p in got.values()], weights=[w[m] for m in got]) if got else None)
        got = {m: p for m, v in ps.items() if (p := match(v, h0, mid, c))}
        if not got:
            break
        h0 = float(np.average([p["h"] for p in got.values()], weights=[w[m] for m in got]))
    return h0, got


def _storm(hour: float, got: dict, ps: dict, w: dict) -> dict:
    return {"hour": hour, "side_km": float(np.average([p["side"] for p in got.values()], weights=[w[m] for m in got])),
            "share": sum(w[m] for m in got), "members": got, "away": [m for m in ps if m not in got], "w": w}


def _own(found: list[dict], ps: dict, w: dict, c: dict) -> list[dict]:
    """One run's low belongs to one storm: the sooner storm keeps it, and the next is settled again from the lows that are left. A
    "storm" that was only the one before it, seen twice, goes."""
    out: list[dict] = []
    for s in found:
        used = {(m, id(q["members"][m]["track"])) for q in out for m in q["members"]}
        if any((m, id(p["track"])) in used for m, p in s["members"].items()):
            free = {m: [p for p in v if (m, id(p["track"])) not in used] for m, v in ps.items()}
            h0, got = _settle(free, w, s["hour"], c)
            if not got or sum(w[m] for m in got) < c["share"]:
                continue
            s = _storm(h0, got, ps, w)
        out.append(s)
    return sorted(out, key=lambda s: s["hour"])


# ----- the ways it could go -----------------------------------------------------------------------------------
def _kmeans(x: np.ndarray, w: np.ndarray, k: int, start: np.ndarray | None = None) -> np.ndarray:
    """Weighted k-means from a fixed start (even shares along the first axis, or the last table's middles), so the same tracks always
    give the same groups."""
    order = np.argsort(x[:, 0], kind="stable")
    cum = np.cumsum(w[order]) / w.sum()
    lab = np.empty(len(x), int)
    lab[order] = np.minimum(k - 1, (cum - 1e-9) * k).astype(int)
    if start is not None:
        lab = np.argmin(((x[:, None] - start[None]) ** 2).sum(-1), axis=1)
    for _ in range(60):
        mid = np.array([np.average(x[lab == j], axis=0, weights=w[lab == j]) if (lab == j).any() else x[0] * np.inf for j in range(k)])
        new = np.argmin(((x[:, None] - mid[None]) ** 2).sum(-1), axis=1)
        if (new == lab).all():
            break
        lab = new
    return lab


def _silhouette(x: np.ndarray, w: np.ndarray, lab: np.ndarray) -> float:
    d = np.sqrt(((x[:, None] - x[None]) ** 2).sum(-1))
    ks = sorted(set(lab.tolist()))
    if len(ks) < 2:
        return -1.0
    s = np.zeros(len(x))
    for i in range(len(x)):
        mean = {}
        for k in ks:
            at = (lab == k) & (np.arange(len(x)) != i)
            mean[k] = np.average(d[i][at], weights=w[at]) if at.any() else None
        a = mean.pop(lab[i])
        b = min(v for v in mean.values() if v is not None)
        s[i] = 0.0 if a is None else (b - a) / max(a, b, 1e-9)
    return float(np.average(s, weights=w))


def whole(shares: list[float], step: int = 1) -> list[int]:
    """Percents to the nearest `step` that add up to 100 (largest remainders)."""
    raw = [100 / step * s / sum(shares) for s in shares]
    out = [math.floor(r + 1e-9) for r in raw]
    for i in sorted(range(len(raw)), key=lambda i: out[i] - raw[i])[: 100 // step - sum(out)]:
        out[i] += 1
    return [step * n for n in out]


def camps(storm: dict, last: list | None = None, most: int | None = None) -> dict:
    """{camps: [{members, share, pct, side_km, km, hour, pa, middle}], split, far}: nearest the left of the storm's path first."""
    c, w = _cfg(), storm["w"]
    one = most == 1
    ms = list(storm["members"])
    x = np.array([[storm["members"][m]["side"] / c["side_scale_km"], storm["members"][m]["h"] / c["hour_scale"]] for m in ms])
    ww = np.array([w[m] for m in ms])
    gone = {"members": storm["away"], "share": sum(w[m] for m in storm["away"]), "away": True} if storm["away"] else None
    apart = not one and bool(gone) and gone["share"] >= c["least_share"] - 1e-9      # "never comes near" is a way of its own, one of the two to four
    old = np.array([[s / c["side_scale_km"], h / c["hour_scale"]] for s, h in last or []])
    tried = {}
    for k in () if one else range(2, int(c["most"]) + 1 - apart):
        if len(set(map(tuple, x.tolist()))) <= k:
            break
        for start in ([old] if len(old) == k else []) + [None]:
            lab = _kmeans(x, ww, k, start)
            if min(ww[lab == j].sum() for j in range(k)) >= c["least_share"]:
                tried[k] = (_silhouette(x, ww, lab), lab)
                break
    if tried:
        split, lab = max(tried.values(), key=lambda t: t[0])
        if len(old) in tried and tried[len(old)][0] >= split - c["keep_within"]:
            split, lab = tried[len(old)]
    else:
        split, lab = 0.0, np.zeros(len(ms), int)
    out = []
    for j in sorted(set(lab.tolist())):
        at = np.flatnonzero(lab == j)
        mid = np.average(x[at], axis=0, weights=ww[at])
        # the one drawn is a real member's track, never a blend: the nearest the middle of the way all along
        p = [storm["members"][ms[i]] for i in at]
        off = from_middle(p, ww[at], wmedian([q["h"] for q in p], ww[at]))
        mm = ms[at[min(range(len(at)), key=lambda i: (off[i], float(((x[at[i]] - mid) ** 2).sum())))]]
        md = lambda key: wmedian([q[key] for q in p], ww[at])
        out.append({"members": [ms[i] for i in at], "share": float(ww[at].sum()), "side_km": md("side"), "km": md("km"),
                    "hour": md("h"), "pa": md("pa"), "middle": mm,
                    "centre": [float(mid[0]), float(mid[1])]})      # on the grouping's scales
    out.sort(key=lambda q: q["side_km"])
    if apart:
        out.append(gone)
    said = out + ([gone] if gone and not apart else [])
    for q, p in zip(said, whole([q["share"] for q in said], int(c["pct_step"]))):
        q["pct"] = p
    return {"camps": out, "split": split, "far": None if apart else gone, "tried": {k: round(v[0], 3) for k, v in tried.items()}}


def from_middle(p: list[dict], w, hour: float) -> list[float]:
    """How far each run's storm keeps from the middle of all of them (km, root mean square), over the hours around the pass in which at
    least half of them have one."""
    at = [{q[0]: (q[1], q[2]) for q in m["track"]} for m in p]
    sums, n = [0.0] * len(p), 0
    for h in sorted({h for a in at for h in a if abs(h - hour) <= _cfg()["middle_h"]}):
        there = [(a[h], k) for a, k in zip(at, w) if h in a]
        if sum(k for _, k in there) < 0.5 * sum(w):
            continue
        ks = [k for _, k in there]
        la, lo = wmedian([q[0] for q, _ in there], ks), wmedian([q[1] for q, _ in there], ks)
        km = [stormtrack.km(la, lo, *a[h]) if h in a else None for a in at]
        far, n = max(d for d in km if d is not None), n + 1
        sums = [t + (far if d is None else d) ** 2 for t, d in zip(sums, km)]
    return [math.sqrt(t / n) if n else 0.0 for t in sums]


def wmedian(v: list[float], w) -> float:
    o = np.argsort(v, kind="stable")
    cum = np.cumsum(np.asarray(w)[o])
    return float(np.asarray(v)[o][int(np.searchsorted(cum, cum[-1] / 2 - 1e-12))])
