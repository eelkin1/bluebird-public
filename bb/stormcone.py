"""    cone(tracks, passes, weights, first_h, last_h, lat, lon) -> {"band": [[km east, km north, half-width km], ...], "inside", "of"} | None

The band is every circle along its middle, joined up. It is built from the runs themselves. Its middle follows the middle of their
storms before, at and after each one's own pass, for as long as at least half of them have one. The `holds` part of the runs that keep
nearest that sets the width, and the band is then widened until that part of all the runs' paths really stay in it, end to end.
`inside` counts the runs that do, so the page never claims a share that isn't so. With fewer runs than `least_runs` there is no band:
a few lines can't show how wide the doubt is.
"""

from __future__ import annotations

import math

import numpy as np

from bb import stormtrack


def cfg() -> dict:
    return stormtrack.cfg()["cone"]


def flat(track: list, lat: float, lon: float) -> np.ndarray:
    """Kilometres east and north of the place on the page's flat map, one row a fix."""
    from bb import stormland
    return np.array([stormland.project(q[1], q[2], lat, lon) for q in track], float)


def dense(xy: np.ndarray, step: float) -> np.ndarray:
    """The path with a point at least every `step` km: straight between its fixes."""
    out = [xy[:1]]
    for a, b in zip(xy, xy[1:]):
        n = max(1, math.ceil(float(np.hypot(*(b - a))) / step))
        out.append(a + (b - a) * (np.arange(1, n + 1) / n)[:, None])
    return np.vstack(out)


def smooth(v: np.ndarray, times: int) -> np.ndarray:
    v = np.array(v, float)
    for _ in range(times):
        if len(v) > 2:
            v[1:-1] = (v[:-2] + 2 * v[1:-1] + v[2:]) / 4
    return v


def quantile(v: np.ndarray, w: np.ndarray, q: float) -> float:
    o = np.argsort(v, kind="stable")
    c = np.cumsum(w[o])
    return float(v[o][min(len(v) - 1, int(np.searchsorted(c, q * c[-1] - 1e-9)))])


def even(xy: np.ndarray, step: float) -> np.ndarray:
    """The path at equal distances."""
    s = np.r_[0, np.cumsum(np.hypot(*np.diff(xy, axis=0).T))]
    at = np.linspace(0, s[-1], max(3, int(round(s[-1] / step)) + 1))
    return np.c_[np.interp(at, s, xy[:, 0]), np.interp(at, s, xy[:, 1])]


def off(p: np.ndarray, band: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(how far each point is outside the band, km, below 0 inside; whether it is beside it and not past its ends)."""
    a, b = band[:-1], band[1:]
    d = b[:, :2] - a[:, :2]
    q = np.maximum(1e-9, (d ** 2).sum(1))
    raw = ((p[:, None] - a[None, :, :2]) * d).sum(-1) / q
    u = np.clip(raw, 0, 1)
    gap = np.hypot(*np.moveaxis(p[:, None] - a[None, :, :2] - u[..., None] * d, -1, 0)) - (a[None, :, 2] + u * (b - a)[None, :, 2])
    k = gap.argmin(1)
    n = np.arange(len(p))
    past = ((k == 0) & (raw[n, 0] < 0)) | ((k == len(a) - 1) & (raw[n, -1] > 1))
    return gap[n, k], ~past


def stays(path: np.ndarray, band: np.ndarray) -> bool:
    """Does a path keep to the band all the way along it? The stretches before it begins and after it ends don't count."""
    gap, beside = off(path, band)
    return bool((gap[beside] <= 1e-6).all() if beside.any() else (gap <= 1e-6).any())


def middle(cut: list[list], passes: list[float], w: np.ndarray, lat: float, lon: float) -> tuple[np.ndarray, float, float]:
    """(the way's middle path, its first and last hour): the middle of the runs' storms so many hours before and after each one's own
    pass, where half of them have one. It starts where the runs first agree on a path: before that many still follow another low, and
    a band around both would say nothing."""
    at = [{q[0] - h: xy for q, xy in zip(t, flat(t, lat, lon))} if t else {} for t, h in zip(cut, passes)]
    lags = np.array(sorted({h for a in at for h in a}))
    on = np.array([sum(k for a, k in zip(at, w) if h in a) >= 0.5 * w.sum() for h in lags], bool)
    lags = lags[_longest(on)] if on.any() else lags[:0]
    got = [tuple(map(np.array, zip(*[(a[h], k) for a, k in zip(at, w) if h in a]))) for h in lags]
    line = np.array([[quantile(xy[:, i], k, 0.5) for i in (0, 1)] for xy, k in got], float)
    if len(line) < 3:
        return line, 0.0, 0.0
    way = np.gradient(line, axis=0)
    way /= np.maximum(1e-9, np.hypot(*way.T))[:, None]
    wide = np.array([quantile(np.abs((xy - m) @ np.array([-d[1], d[0]])), k, cfg()["holds"]) for (xy, k), m, d in zip(got, line, way)])
    first = int(np.argmax(wide <= max(cfg()["flare"] * wide.min(), cfg()["least_km"])))
    first = min(first, max(0, int(np.searchsorted(lags, -6.0))))         # but always before it passes
    return line[first:], float(lags[first]), float(lags[-1])


def cone(tracks: list[list], passes: list[float], w, first_h: float, last_h: float, lat: float, lon: float) -> dict | None:
    c, w = cfg(), np.asarray(w, float)
    if len(tracks) < c["least_runs"]:
        return None
    cut = [[q for q in t if first_h <= q[0] <= last_h] for t in tracks]
    line, a, b = middle(cut, passes, w, lat, lon)
    if len(line) < 3:
        return None
    far = float(np.hypot(*np.diff(line, axis=0).T).sum())
    step = min(float(c["step_km"]), max(5.0, far / 8))              # a storm that hardly moves still has a band
    cut = [[q for q in t if a <= q[0] - h <= b] for t, h in zip(cut, passes)]
    paths = [dense(flat(t, lat, lon), step / 2) if t else None for t in cut]
    line = smooth(even(dense(smooth(line, 1), step / 2), step), 6)
    along = np.gradient(line, axis=0)
    along /= np.maximum(1e-9, np.hypot(*along.T))[:, None]
    left = np.c_[-along[:, 1], along[:, 0]]
    side = np.full((len(paths), len(line)), np.nan)                 # each path's distance to the left of the line, at each of its points
    for i, p in enumerate(paths):
        if p is None:
            continue
        d2 = ((p[:, None] - line[None]) ** 2).sum(-1)
        k = d2.argmin(1)
        d = ((p - line[k]) * left[k]).sum(1)
        keep = ((k > 0) & (k < len(line) - 1)) | (far < c["still_km"])
        for g in np.unique(k[keep]):
            side[i, g] = np.median(d[keep & (k == g)])
        on = np.flatnonzero(~np.isnan(side[i]))
        if len(on) > 1:
            side[i, on[0]:on[-1] + 1] = np.interp(np.arange(on[0], on[-1] + 1), on, side[i, on])
    has = ~np.isnan(side)
    use = _longest((has * w[:, None]).sum(0) >= 0.5 * w.sum())
    if len(use) < 3:
        return None
    side, has, line, left = side[:, use], has[:, use], line[use], left[use]
    mid = np.array([quantile(side[has[:, g], g], w[has[:, g]], 0.5) for g in range(len(use))])
    wide = np.array([max(1.0, quantile(np.abs(side[has[:, g], g] - mid[g]), w[has[:, g]], c["holds"])) for g in range(len(use))])
    wide = smooth(wide, 8)
    # the runs that keep nearest the middle all along set the width
    worst = np.array([np.nanmax(np.abs(side[i] - mid) / wide) if has[i].any() else np.inf for i in range(len(paths))])
    o = np.argsort(worst, kind="stable")
    near = o[: int(np.searchsorted(np.cumsum(w[o]), c["holds"] * w.sum() - 1e-9)) + 1]
    near = near[np.isfinite(worst[near])]
    with np.errstate(all="ignore"):
        lo = np.array([np.nanmin(side[near, g]) if has[near, g].any() else mid[g] for g in range(len(line))])
        hi = np.array([np.nanmax(side[near, g]) if has[near, g].any() else mid[g] for g in range(len(line))])
    n = int(c["smooth"])
    lo, hi = smooth(lo, n), smooth(hi, n)
    r0 = np.maximum((hi - lo) / 2, c["least_km"])
    at = line + left * ((hi + lo) / 2)[:, None]
    total, best = w.sum(), None
    for k in np.arange(0.7, 4.01, 0.05):                            # the narrowest of these that holds as many as it says
        band = np.rint(np.c_[at, np.maximum(r0 * k, c["least_km"])])      # as the page gets it, so the count is of that one
        ok = np.array([p is not None and stays(p, band) for p in paths])
        if (ok * w).sum() >= c["holds"] * total - 1e-9 and ok.sum() >= c["holds"] * len(paths) - 1e-9:
            best = band, int(ok.sum())
            break
    if best is None or float(best[0][:, 2].max()) > c["most_km"]:
        return None
    return {"band": [[int(v) for v in q] for q in best[0]], "inside": best[1], "of": len(paths), "hours": [a, b]}


def _longest(on: np.ndarray) -> np.ndarray:
    """The longest unbroken stretch of True."""
    best, run = [], []
    for i, x in enumerate(on):
        run = run + [i] if x else []
        if len(run) > len(best):
            best = run
    return np.array(best, int)


def strays(q: dict, track: list, hour: float, lat: float, lon: float) -> float:
    """How far a run keeps from the band's middle while it is in it, as a part of the half-width: 0 along the middle, 1 at the edge (mean)."""
    p = flat([x for x in track if q["hours"][0] <= x[0] - hour <= q["hours"][1]], lat, lon)
    if len(p) < 3:
        return 9.0
    band = np.array(q["band"], float)
    p, thin = dense(p, 30.0), np.c_[band[:, :2], np.zeros(len(band))]
    gap, beside = off(p, thin)
    near = ((p[:, None] - band[None, :, :2]) ** 2).sum(-1).argmin(1)
    return float(np.mean((gap / band[near, 2])[beside])) if beside.any() else 9.0


def way(passes: dict, w: dict, members: list, first_h: float, last_h: float, lat: float, lon: float) -> tuple:
    """(the run to draw for these members, their band or None)."""
    from bb import stormcamps
    ps, ww = [passes[m] for m in members], [w[m] for m in members]
    gap = stormcamps.from_middle(ps, ww, stormcamps.wmedian([p["h"] for p in ps], ww))
    side, k = np.array([p["side"] for p in ps]), np.array(ww)
    fit = [i for i in range(len(ps)) if quantile(side, k, 0.25) <= side[i] <= quantile(side, k, 0.75)]
    best = sorted(fit, key=lambda i: gap[i])[: int(cfg()["tries"])]
    q = cone([p["track"] for p in ps], [p["h"] for p in ps], ww, first_h, last_h, lat, lon)
    i = min(best, key=lambda i: strays(q, ps[i]["track"], ps[i]["h"], lat, lon)) if q else best[0]
    return members[i], q
