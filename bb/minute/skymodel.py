"""The HRRR's sky in the live look's own form, so the same drawing shows both: what is really up there, and what the model says.

For each hour (the model's own hours, never a moment between them): where it has cloud, its top and underside, how thick that
cloud is to light (from the model's cloud water and ice in the column), and its rain or snow. Every value is the nearest model
point's; the grid is 3 km. Read by byte range from the public files, about 10 MB an hour of forecast.
"""

from __future__ import annotations

import datetime as dt
import re

import numpy as np

from bb.minute import hrrr as H
from bb.minute import sky as K
from bb.minute import skydoc as D

UTC = dt.timezone.utc
FIELDS = {("REFC", "entire atmosphere"): "dbz", ("CSNOW", "surface"): "snow", ("SNOWC", "surface"): "ground", ("TCOLW", "entire atmosphere"): "water", ("TCOLI", "entire atmosphere"): "ice",
          ("LCDC", "low cloud layer"): "low", ("MCDC", "middle cloud layer"): "mid", ("HCDC", "high cloud layer"): "high", ("TCDC", "entire atmosphere"): "all",
          ("HGT", "cloud base"): "base", ("HGT", "cloud top"): "top"}


def url(run: dt.datetime, hour: int) -> str:
    return f"{H.BUCKET}/hrrr.{run:%Y%m%d}/conus/hrrr.t{run:%H}z.wrfsfcf{hour:02d}.grib2"


def ranges(idx: str) -> dict[str, tuple[int, int | None]]:
    """{our name: byte range} for the fields of the hour itself (not the hour's maximum or average)."""
    rows = [r.split(":") for r in idx.splitlines() if r.count(":") >= 5]
    out = {}
    for i, r in enumerate(rows):
        name = FIELDS.get((r[3], r[4]))
        if name and re.fullmatch(r"anl|\d+ hour fcst", r[5]):
            out[name] = (int(r[1]), int(rows[i + 1][1]) - 1 if i + 1 < len(rows) else None)
    return out


class Grid:
    """For each cell of a square round the spot, the model point nearest to it; found once, since the model's grid never moves."""

    def __init__(self, lat: float, lon: float, half_km: float, cell_km: float):
        self.half_km, self.la, self.lo = half_km, *K.ground(lat, lon, half_km, cell_km)
        self.n, self.idx, self.out = self.la.shape[0], None, None

    def find(self, la: np.ndarray, lo: np.ndarray, step_km: float = 3.0) -> None:
        lo = (lo + 180) % 360 - 180
        c = np.cos(np.radians(self.la.mean()))
        pad = 0.1
        near = np.flatnonzero((la > self.la.min() - pad) & (la < self.la.max() + pad) & (lo > self.lo.min() - pad / c) & (lo < self.lo.max() + pad / c))
        if not len(near):
            raise ValueError("the spot is outside the HRRR's area")
        idx, far = np.empty(self.n * self.n, int), np.empty(self.n * self.n)
        y, x = self.la.ravel(), self.lo.ravel()
        for a in range(0, len(y), 256):                    # a strip at a time: little memory
            j = near[np.abs(la[near] - y[a:a + 256].mean()) < np.ptp(y[a:a + 256]) + 0.1]
            if not len(j):
                idx[a:a + 256], far[a:a + 256] = near[0], np.inf
                continue
            d = (la[j][None] - y[a:a + 256, None]) ** 2 + ((lo[j][None] - x[a:a + 256, None]) * c) ** 2
            k = d.argmin(1)
            idx[a:a + 256], far[a:a + 256] = j[k], np.sqrt(d[np.arange(len(k)), k]) * K.KM_PER_DEG
        self.idx, self.out = idx.reshape(self.n, self.n), (far > step_km).reshape(self.n, self.n)

    def take(self, v: np.ndarray) -> np.ndarray:
        return np.where(self.out, np.nan, v[self.idx]).astype("f4")


def message(blob: bytes, grids: dict[str, Grid]) -> dict[str, np.ndarray]:
    import eccodes
    g = eccodes.codes_new_from_message(blob)
    try:
        if any(q.idx is None for q in grids.values()):
            la, lo = eccodes.codes_get_array(g, "latitudes"), eccodes.codes_get_array(g, "longitudes")
            for q in grids.values():
                if q.idx is None:
                    q.find(la, lo)
        eccodes.codes_set(g, "missingValue", 9.999e20)
        v = eccodes.codes_get_values(g)
        v[v > 9e19] = np.nan
        return {k: q.take(v) for k, q in grids.items()}
    finally:
        eccodes.codes_release(g)


def clouds(f: dict[str, np.ndarray], c: dict) -> dict[str, np.ndarray]:
    """top, base (m), thick (optical depth), kind per cell, as bb.minute.sky.clouds gives them for the satellite; `sure` is
    False where the files give no top and `under` where they give no underside: those are drawn, never quoted."""
    cover = np.nan_to_num(f["all"])
    on = cover >= c["cover_pct"]
    water, ice = np.nan_to_num(f["water"]) * 1000, np.nan_to_num(f["ice"]) * 1000           # g/m2
    thick = c["per_water"] * water + c["per_ice"] * ice
    top, base = f["top"], f["base"]
    sure = np.isfinite(top) & (top > 0) & np.isfinite(base)
    # about four cloudy cells in ten have no top in the files, most of them an underside: the top is then worked out from the
    # thickness. A few have neither.
    ice_like = (ice > water) | (np.nan_to_num(base) > 6000)
    thick = np.where(on, np.clip(thick, c["veil_thick"], K.THICK_MAX), 0.0)
    part = np.isfinite(base) & ~sure
    lvl = np.where(np.nan_to_num(f["high"]) >= c["cover_pct"], c["veil_m"][2], np.where(np.nan_to_num(f["mid"]) >= c["cover_pct"], c["veil_m"][1], c["veil_m"][0]))
    made = np.nan_to_num(base) + D.depth_guess(thick, np.where(ice_like, K.ICE, K.WATER))
    top = np.where(on, np.where(sure, top, np.where(part, made, lvl)), np.nan)
    base = np.where(on, np.where(sure | part, np.minimum(base, top - 150), lvl - 600), np.nan)
    kind = np.where(~on, K.CLEAR, np.where(ice_like | (~sure & ~part & (lvl == c["veil_m"][2])), K.ICE, K.WATER)).astype(np.uint8)
    return {"top": top, "base": base, "thick": thick, "kind": kind, "seen": np.isfinite(f["all"]), "sure": sure | ~on, "under": sure | part}


def layers(c: dict, cfg: dict) -> dict[str, np.ndarray]:
    dry = np.isnan(c["top"])
    return {"top": K.top_byte(c["top"], cfg), "base": np.where(dry, 0, K.top_byte(np.where(dry, 0, c["base"]), cfg)),
            "thick": np.where(dry, 0, np.maximum(1, K.thick_byte(c["thick"])))}


def frame(got: dict[str, dict[str, np.ndarray]], at: dt.datetime, run: dt.datetime, cfg: dict, sun: float) -> dict:
    """One hour as the page draws it. got: {"near" | "far": {field: grid}}."""
    m, out = cfg["model"], {"at": D.iso(at), "run": D.iso(run), "sat": "HRRR"}
    for k in ("near", "far"):
        c = clouds(got[k], m)
        out[k] = {"half_km": m[k]["half_km"], **K.pack(layers(c, cfg))}
        if k == "near":
            over = K.over(c, m[k]["cell_km"], max(cfg["over"]["km"], m[k]["cell_km"]))
            n = (c["top"].shape[0] - 1) // 2
            if not c["sure"][n, n]:
                over.pop("top_m", None)
            out["over"], out["base_m"] = over, round(float(c["base"][n, n])) if c["under"][n, n] and np.isfinite(c["base"][n, n]) else None
    z, snow = np.nan_to_num(got["near"]["dbz"], nan=-99.0), np.nan_to_num(got["near"]["snow"]) > 0.5
    wet = z > 5
    if wet.any():
        out["rain"] = {"at": D.iso(at), "strikes": [], "wet": True, "half_km": m["near"]["half_km"],
                       **K.pack({"dbz": np.where(wet, np.clip(np.rint(z * 3), 1, 255), 0), "snow": snow.astype(np.uint8)})}
    out["words"] = words(out, z, snow, sun)
    return out


def words(f: dict, z: np.ndarray, snow: np.ndarray, sun: float) -> dict:
    o, more = f["over"], []
    if o.get("cover") is None:
        return {"line": "HRRR doesn't reach this place.", "more": []}
    if o["cover"] < 0.1:
        line = "HRRR has clear sky here."
    elif "top_m" not in o:
        line = "HRRR has cloud here."
        if f["base_m"] is not None:
            more.append(f"Its underside is at {D.feet(f['base_m'])}. The model's files give no top for it.")
    else:
        line = f"HRRR has {D.kind_words(o)} here, tops near {D.feet(o['top_m'])}."
        if f["base_m"] is not None:
            more.append(f"Its underside is at {D.feet(f['base_m'])}.")
        if sun > 0:
            more.append(D.sun_words(o["thick"]))
    n = (z.shape[0] - 1) // 2
    if z[n, n] > 15:
        more.insert(0, f"It has {'snow' if snow[n, n] else 'rain'} in the air over you.")
    return {"line": line, "more": more}


def frames(spot: dict, at: dt.datetime, cfg: dict, get_range, ready_min: float) -> dict:
    """The hour it is and the next ones, from the newest run whose files are up: {run, frames, snow_ground}."""
    m = cfg["model"]
    run = (at - dt.timedelta(minutes=ready_min)).replace(minute=0, second=0, microsecond=0)
    first = (at + dt.timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
    grids = {k: Grid(spot["lat"], spot["lon"], m[k]["half_km"], m[k]["cell_km"]) for k in ("near", "far")}
    out, ground = [], None
    for h in range(m["hours"]):
        valid = first + dt.timedelta(hours=h)
        u = url(run, round((valid - run).total_seconds() / 3600))
        got: dict[str, dict] = {"near": {}, "far": {}}
        want = ranges(get_range(u + ".idx", None).decode())
        if set(FIELDS.values()) - set(want):
            raise LookupError("an HRRR file without its cloud fields")
        for name, (a, b) in want.items():
            for k, v in message(get_range(u, f"bytes={a}-{'' if b is None else b}"), grids).items():
                got[k][name] = v
        if ground is None:
            n = (got["near"]["ground"].shape[0] - 1) // 2
            ground = float(np.nanmean(got["near"]["ground"][n - 2:n + 3, n - 2:n + 3]))
        out.append(frame(got, valid, run, cfg, D.sun_height(valid, spot["lat"], spot["lon"])))
    return {"run": D.iso(run), "frames": out, "snow_ground_pct": None if ground is None or np.isnan(ground) else round(ground)}
