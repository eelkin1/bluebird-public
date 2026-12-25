"""The cloud under the cloud: what stands below the tops the satellite sees.

    python -m bb.minute.skyunder --day YYYY-MM-DD --hour 15 [--places "Name,lat,lon;..."]     scores it against airports left out

A satellite sees the top of a thick cloud and nothing beneath it. Four things say what is there:
- the HRRR's own cloud cover at each of its heights, for the hour nearest the scan (no step between hours is made up);
- the airports' ceilometers, which measure the lowest cloud: they move the model's lowest cloud to where they measure it, take
  away low cloud where they see none, and add it where the model has none;
- the radar: rain that is falling comes out of cloud, so there is cloud at least up to the top of the echo;
- the satellite: where it sees no cloud there is none, nothing stands above the top it sees, and cloud thin enough for the
  satellite to see through hides nothing the model alone could add.
All of it is an estimate except the airports' own numbers, and the page says so.
"""

from __future__ import annotations

import datetime as dt
import re
import time

import numpy as np

from bb.minute import hrrr as H
from bb.minute import sky as K

UTC = dt.timezone.utc
MAX_LAYERS = 3


def url(run: dt.datetime, hour: int) -> str:
    return f"{H.BUCKET}/hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfnatf{hour:02d}.grib2"


def ranges(idx: str, c: dict) -> dict[tuple[str, int], tuple[int, int]]:
    """{(field, level): byte range}: the cover on every level up to `levels`, and the height of every `height_every`th."""
    rows = [r.split(":") for r in idx.splitlines() if r.count(":") >= 5]
    want = {("FRACCC", k) for k in range(1, c["levels"] + 1)} | {("HGT", k) for k in height_levels(c)}
    out = {}
    for i, r in enumerate(rows[:-1]):
        m = re.fullmatch(r"(\d+) hybrid level", r[4])
        if m and (r[3], int(m[1])) in want and re.fullmatch(r"anl|\d+ hour fcst", r[5]):
            out[(r[3], int(m[1]))] = (int(r[1]), int(rows[i + 1][1]) - 1)
    if want - set(out):
        raise LookupError("an HRRR file without its cloud by height")
    return out


def height_levels(c: dict) -> list[int]:
    return sorted({1, c["levels"], *range(c["height_every"], c["levels"], c["height_every"])})


def fetch(spot: dict, at: dt.datetime, cfg: dict, get_range, ready_min: float) -> dict:
    """The hour nearest `at` from the newest run that is up: {run, valid, near, far: {cover (levels, n, n; 0-1), high (m)}}."""
    from bb.minute import skymodel as M
    c, m = cfg["under"], cfg["model"]
    run = (at - dt.timedelta(minutes=ready_min)).replace(minute=0, second=0, microsecond=0)
    valid = (at + dt.timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
    grids = {k: M.Grid(spot["lat"], spot["lon"], m[k]["half_km"], m[k]["cell_km"]) for k in ("near", "far")}
    u = url(run, round((valid - run).total_seconds() / 3600))
    got: dict[str, dict] = {"near": {}, "far": {}}
    for key, (a, b) in ranges(get_range(u + ".idx", None).decode(), c).items():      # one at a time: little memory
        for k, v in M.message(get_range(u, f"bytes={a}-{b}"), grids).items():
            got[k][key] = v
    ks, lv = np.arange(1, c["levels"] + 1), height_levels(c)
    out = {"run": run, "valid": valid}
    for k, f in got.items():
        hs = np.stack([f[("HGT", q)] for q in lv])
        high = np.empty((len(ks), *hs.shape[1:]), "f4")
        for i, q in enumerate(ks):                   # the levels run smoothly upward: within 200 m of the files' own
            j = min(max(np.searchsorted(lv, q) - 1, 0), len(lv) - 2)
            w = (q - lv[j]) / (lv[j + 1] - lv[j])
            high[i] = hs[j] * (1 - w) + hs[j + 1] * w
        out[k] = {"cover": np.nan_to_num(np.stack([f[("FRACCC", q)] for q in ks])).astype("f4"), "high": high, "cell_km": m[k]["cell_km"]}
    return out


# layers -----------------------------------------------------------------------------------------------------------------
def runs(cover: np.ndarray, high: np.ndarray, tops: np.ndarray, c: dict) -> tuple[np.ndarray, np.ndarray]:
    """The cloud layers of each cell below `tops`, lowest first: (undersides, tops), each (MAX_LAYERS, n, n), NaN where there are
    no more. A gap thinner than `gap_m` is no gap; a fourth layer joins the third."""
    n = cover.shape[1:]
    b, t = np.full((MAX_LAYERS, *n), np.nan), np.full((MAX_LAYERS, *n), np.nan)
    at = np.full(n, -1)
    mid = (high[1:] + high[:-1]) / 2
    lo, hi = np.concatenate([high[:1], mid]), np.concatenate([mid, high[-1:]])
    jj, ii = np.indices(n)
    for k in range(cover.shape[0]):
        on = (cover[k] >= c["cover"]) & (lo[k] < tops)
        same = on & (at >= 0) & ((lo[k] - np.nan_to_num(t[np.maximum(at, 0), jj, ii], nan=-1e9) < c["gap_m"]) | (at == MAX_LAYERS - 1))
        new = on & ~same
        at = at + new
        b[at[new], jj[new], ii[new]] = lo[k][new]
        t[at[on], jj[on], ii[on]] = np.minimum(hi[k], tops)[on]
    return b, t


def tidy(b: np.ndarray, t: np.ndarray, gap_m: float) -> tuple[np.ndarray, np.ndarray]:
    """Layers in order again after a change: empty ones dropped, touching ones joined."""
    gone = ~(t - b > 50)
    b, t = np.where(gone, np.nan, b), np.where(gone, np.nan, t)
    o = np.argsort(np.where(np.isnan(b), np.inf, b), 0, kind="stable")
    b, t = np.take_along_axis(b, o, 0), np.take_along_axis(t, o, 0)
    for _ in range(len(b) - 1):
        for i in range(len(b) - 1):
            j = np.isfinite(b[i + 1]) & (b[i + 1] - t[i] < gap_m)
            t[i] = np.where(j, np.fmax(t[i], t[i + 1]), t[i])
            b[i + 1], t[i + 1] = np.where(j, np.nan, b[i + 1]), np.where(j, np.nan, t[i + 1])
        o = np.argsort(np.where(np.isnan(b), np.inf, b), 0, kind="stable")
        b, t = np.take_along_axis(b, o, 0), np.take_along_axis(t, o, 0)
    return b, t


def ceiling(a: dict, share: dict, least: float = 0.4) -> float | None:
    """The lowest cloud an airport measures that covers a good part of its sky, metres above sea level."""
    return min((h + a["elev"] for s, h in a["layers"] if share[s] >= least), default=None)


def by_airports(b: np.ndarray, t: np.ndarray, tops: np.ndarray, cell_km: float, aps: list[dict], share: dict, c: dict, see: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The model's lowest cloud, moved to where the airports measure it. Under thin cloud (`see`) only a mostly covered sky counts."""
    n = (b.shape[1] - 1) // 2
    y, x = np.mgrid[n:-n - 1:-1, -n:n + 1] * cell_km
    b, t = np.concatenate([b, np.full((1, *b.shape[1:]), np.nan)]), np.concatenate([t, np.full((1, *t.shape[1:]), np.nan)])
    near = np.full(x.shape, np.inf)
    who = np.full(x.shape, -1)
    for i, a in enumerate(aps):
        d = np.hypot(x - a["x"], y - a["y"])
        who, near = np.where(d < near, i, who), np.minimum(d, near)
    shift, weigh = np.zeros(x.shape), np.full(x.shape, 0.15)
    for i, a in enumerate(aps):
        d, up = np.hypot(x - a["x"], y - a["y"]), a["elev"] + c["sees_m"]
        mine, cb = (who == i) & (d <= c["airport_km"]), ceiling(a, share)
        if cb is None:                               # its sensor sees no real cloud up to 12,000 ft
            b = np.where(mine[None], np.maximum(b, up), b)
            continue
        first = np.full(x.shape, -1e9)
        first[mine] = cb
        early = mine & np.isfinite(b[0]) & (cb - b[0] > c["same_m"])          # the model has cloud well below it: cut away
        b = np.where(early[None], np.maximum(b, cb), b)
        none = mine & (~see | (ceiling(a, share, 0.7) is not None)) & (cb < tops - 100) & ~(np.nanmin(np.where(np.isnan(b), np.inf, b), 0) < cb + c["same_m"])
        b[-1], t[-1] = np.where(none, cb, b[-1]), np.where(none, np.minimum(cb + c["added_m"], tops), t[-1])
        j, k = round(n - a["y"] / cell_km), round(n + a["x"] / cell_km)
        if 0 <= j < b.shape[1] and 0 <= k < b.shape[2]:
            low = np.nanmin(b[:, j, k]) if np.isfinite(b[:, j, k]).any() else np.nan
            if np.isfinite(low) and abs(cb - low) <= c["same_m"]:
                w = np.exp(-(d / c["airport_km"]) ** 2)
                shift, weigh = shift + w * (cb - low), weigh + w
    b, t = tidy(b, t, c["gap_m"])
    b[0] = np.minimum(b[0] + shift / weigh, t[0] - 100)
    return b, t


def by_radar(b: np.ndarray, t: np.ndarray, tops: np.ndarray, echo: np.ndarray, c: dict) -> tuple[np.ndarray, np.ndarray]:
    """`echo`: the height of the top of the falling part, NaN where it is dry. There is cloud up to there."""
    wet = np.isfinite(echo) & np.isfinite(tops)
    if not wet.any():
        return b, t
    rainy = b[0][wet & np.isfinite(b[0]) & (b[0] < 4000)]
    usual = float(np.median(rainy)) if rainy.size else c["rain_base_m"]
    first = np.where(np.isfinite(b[0]) & (b[0] < echo), b[0], np.minimum(usual, echo - 300))
    b2, t2 = np.concatenate([b, first[None]]), np.concatenate([t, np.minimum(echo, tops)[None]])
    b2[-1], t2[-1] = np.where(wet, b2[-1], np.nan), np.where(wet, t2[-1], np.nan)
    return tidy(b2, t2, c["gap_m"])


def share_out(c: dict, cell_km: float, prof: dict | None, aps: list[dict], echo: np.ndarray | None, guess: np.ndarray, share: dict, u: dict, grid_km: float) -> tuple[np.ndarray, dict] | None:
    """The satellite's clouds with what stands under their tops: (the underside of the top cloud on the satellite's cells, and
    `under`: {name: (n, n)} on the model's cells). None without the model's cloud."""
    if prof is None:
        return None
    step = round(grid_km / cell_km)
    size = prof["cover"].shape[1]
    m, q = (size - 1) // 2, (c["top"].shape[0] - 1) // 2
    pick = np.clip(q + np.arange(-m, m + 1) * step, 0, 2 * q)
    cut = np.ix_(pick, pick)
    tops, thick, kind, own = c["top"][cut], c["thick"][cut], c["kind"][cut], guess[cut]
    lim = np.where(np.isnan(tops), -1e9, tops)
    see = thick < u["see_through"]
    b, t = runs(prof["cover"], prof["high"], lim, u)
    b, t = tidy(np.where(see[None], np.nan, b), np.where(see[None], np.nan, t), u["gap_m"])
    b, t = by_airports(b, t, np.where(see, np.nan_to_num(own, nan=-1e9), lim), grid_km, aps, share, u, see)
    b, t = tidy(b, np.minimum(t, lim[None]), u["gap_m"])
    if echo is not None:
        b, t = by_radar(b, t, np.where(np.isnan(tops) | see, np.nan, tops), echo[cut], u)
    # the highest layer that reaches the cloud the satellite sees is that cloud; the rest stand under it
    nl = np.isfinite(b).sum(0)
    jj, ii = np.indices(nl.shape)
    last = np.maximum(nl - 1, 0)
    top_t, top_b = t[last, jj, ii], b[last, jj, ii]
    joined = (nl > 0) & (np.nan_to_num(top_t) >= own - u["join_m"])
    base = np.where(joined, np.minimum(top_b, own), own)
    b[last[joined], jj[joined], ii[joined]], t[last[joined], jj[joined], ii[joined]] = np.nan, np.nan
    b, t = tidy(b, np.minimum(t, np.where(joined, np.inf, own - 100)[None]), u["gap_m"])
    nl = np.isfinite(b).sum(0)
    hi = np.maximum(nl - 1, 0)
    out = {"top": t[hi, jj, ii], "base": b[hi, jj, ii], "top2": np.where(nl > 1, t[0], np.nan), "base2": np.where(nl > 1, b[0], np.nan)}
    big = np.clip(np.rint((np.arange(2 * q + 1) - q) / step).astype(int) + m, 0, 2 * m)
    wide = base[np.ix_(big, big)]                    # unknown where the model's cell has a hole the satellite's cell hasn't
    whole = np.where(np.isnan(c["top"]) | (c["thick"] < u["see_through"]) | np.isnan(wide), guess, np.minimum(wide, np.nan_to_num(c["top"]) - 150))
    return np.maximum(whole, 30), out


def column(under: dict | None, base: np.ndarray, c: dict) -> list[tuple[float, float]]:
    """The layers straight overhead, lowest first: [(underside, top), ...] in metres."""
    q = (c["top"].shape[0] - 1) // 2
    out = []
    if under:
        m = (under["top"].shape[0] - 1) // 2
        out = [(float(under[f"base{k}"][m, m]), float(under[f"top{k}"][m, m])) for k in ("2", "") if np.isfinite(under[f"top{k}"][m, m])]
    if np.isfinite(c["top"][q, q]):
        out.append((float(base[q, q]), float(c["top"][q, q])))
    return out


# the check --------------------------------------------------------------------------------------------------------------
def left_out(place: str, lat: float, lon: float, at: dt.datetime, cfg: dict) -> list[dict]:
    """Each airport near the place left out in turn: what it measures, and what the block shows over it without its help."""
    from bb.minute import radar as R
    from bb.minute import skydoc as D
    from bb.minute.service import _get_range
    spot = {"place": place, "lat": lat, "lon": lon, "tz": "UTC"}

    def patient(u: str) -> bytes:                    # the reports' archive refuses now and then
        for wait in (3, 8, 15):
            try:
                return R.http_get(u)
            except OSError:
                time.sleep(wait)
        return R.http_get(u)
    c = {**cfg, "airports": {**cfg["airports"], "km": 72, "most": 14}}
    prof = fetch(spot, at, cfg, _get_range, 60)
    look = K.look(lat, lon, at, cfg, R.http_get, _get_range, photo=False)
    aps, rain = D.airports(lat, lon, at, c, patient), D.falling(lat, lon, at, cfg, R.http_get)
    near, cell, out = look["near"], cfg["grids"]["near"]["cell_km"], []
    q = (near["top"].shape[0] - 1) // 2
    for a in aps:
        j, i = round(q - a["y"] / cell), round(q + a["x"] / cell)
        if not (0 <= j <= 2 * q and 0 <= i <= 2 * q):
            continue
        rest = [x for x in aps if x is not a][:cfg["airports"]["most"]]
        old, _ = D.bases(near, cell, rest)
        base, under = D.stand(near, cell, rest, prof["near"], rain, cfg)
        m = (under["top"].shape[0] - 1) // 2
        jj, ii = round(m + (j - q) / 3), round(m + (i - q) / 3)
        cloudy = np.isfinite(near["top"][j, i])
        lows = [float(v) for v in (under["base2"][jj, ii], under["base"][jj, ii], base[j, i] if cloudy else np.nan) if np.isfinite(v)]
        out.append({"place": place, "id": a["id"], "said": ceiling(a, D.SHARE, 0.7), "sky": bool(cloudy), "top": float(near["top"][j, i]),
                    "old": float(old[j, i]) if cloudy else None, "new": min(lows) if lows else None})
    return out


def tally(rows: list[dict], sees: float) -> dict:
    """Of airports with a ceiling: how often the block has cloud below 12,000 ft over them, and how far off its underside is. Of
    those with none: how often the block invents one."""
    low = lambda v: v is not None and v < sees
    has, no = [r for r in rows if r["said"] is not None and r["said"] < sees], [r for r in rows if r["said"] is None]
    out = {"with_ceiling": len(has), "without": len(no)}
    for k in ("old", "new"):
        out[k] = {"found": sum(low(r[k]) for r in has), "invented": sum(low(r[k]) for r in no),
                  "off_m": round(float(np.median([abs(r[k] - r["said"]) for r in has if low(r[k])])))if any(low(r[k]) for r in has) else None}
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from pathlib import Path

    import yaml
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--day", required=True)
    ap.add_argument("--hour", type=int, required=True)
    ap.add_argument("--places", required=True)
    a = ap.parse_args(argv)
    cfg = yaml.safe_load((Path(__file__).resolve().parents[2] / "config" / "minute.yaml").read_text())["sky"]
    at = dt.datetime.fromisoformat(a.day).replace(hour=a.hour, minute=10, tzinfo=UTC)
    rows = []
    for p in a.places.split(";"):
        name, la, lo = p.split(",")
        rows += left_out(name, float(la), float(lo), at, cfg)
    print(json.dumps({"day": a.day, "hour": a.hour, "tally": tally(rows, cfg["under"]["sees_m"]), "rows": rows}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
