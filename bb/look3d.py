"""Bake a real 3D scene from HRRR: a box of native 3 km cells of cloud, snow and rain by height, plus the terrain.

The scene file is JSON: terrain as int16 metres (base64), and per frame a sparse list of voxels, 7 bytes each
(uint32 index = (level * ny + row) * nx + col, then cloud, snow, rain bytes), plus the box-mean height of each level.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np
import yaml

from bb import grib

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "look3d.yaml"


def load_config(path: Path = CONFIG) -> dict:
    return yaml.safe_load(path.read_text())


# ---- pure parts (tested offline) ------------------------------------------------------------------------------

def box_indices(lats: np.ndarray, lons: np.ndarray, lat: float, lon: float, half: int) -> tuple[int, int, int, int]:
    """Rows j0:j1 and columns i0:i1 of the native-grid block centred on the grid point nearest (lat, lon).
    lats/lons are 2D (ny, nx); lon in either -180..180 or 0..360."""
    lon360 = lon % 360.0
    glon = np.mod(lons, 360.0)
    dlon = (glon - lon360 + 180.0) % 360.0 - 180.0
    d2 = (lats - lat) ** 2 + (dlon * math.cos(math.radians(lat))) ** 2
    j, i = np.unravel_index(int(np.argmin(d2)), d2.shape)
    ny, nx = lats.shape
    if j - half < 0 or i - half < 0 or j + half >= ny or i + half >= nx:
        raise ValueError("the box runs off the model grid")
    return int(j - half), int(j + half + 1), int(i - half), int(i + half + 1)


def quantize(x: np.ndarray, floor: float, top: float) -> np.ndarray:
    """kg/kg -> byte: 0 = below floor (empty), 1..255 log-spaced from floor to top (top and above = 255)."""
    x = np.asarray(x, dtype=np.float64)
    out = np.zeros(x.shape, dtype=np.uint8)
    on = x >= floor
    lo, hi = math.log10(floor), math.log10(top)
    q = 1.0 + 254.0 * (np.log10(np.maximum(x[on], floor)) - lo) / (hi - lo)
    out[on] = np.clip(np.rint(q), 1, 255).astype(np.uint8)
    return out


def dequantize(q: int, floor: float, top: float) -> float:
    """The inverse the page uses (written into the scene file as text too)."""
    if q <= 0:
        return 0.0
    lo, hi = math.log10(floor), math.log10(top)
    return 10 ** (lo + (q - 1) / 254.0 * (hi - lo))


VOX1 = [("i", "<u4"), ("c", "u1"), ("s", "u1"), ("r", "u1")]
VOX2 = VOX1 + [("h", "u1")]          # + relative humidity, byte = round(RH% * 2.54): tells cloud from falling snow


def rh_over_ice(rh_water: np.ndarray, t_k: np.ndarray) -> np.ndarray:
    """RH (%) with respect to ice below 0 °C, with respect to water above (Magnus forms, WMO 2008 constants). HRRR's
    RH is over water, so ice-saturated cloud at -20 °C reads only ~82 %; over ice it reads ~100 %."""
    t = np.asarray(t_k, dtype=float) - 273.15
    esw = np.exp(17.62 * t / (243.12 + t))
    esi = np.exp(22.46 * t / (272.62 + t))
    return np.where(t < 0.0, np.asarray(rh_water, dtype=float) * esw / esi, rh_water)


def bake_frame(channels: dict[str, list[np.ndarray]], heights: list[np.ndarray], terrain: np.ndarray,
               quant: dict, rh: list[np.ndarray] | None = None, dbz: list[np.ndarray] | None = None) -> dict:
    """One forecast hour. channels[name][k] is the (ny, nx) mixing ratio summed for level k; heights[k] the level's
    geopotential height (m); rh[k] (optional) the level's relative humidity in %. Returns the sparse voxels and each
    level's box-mean height."""
    names = ("cloud", "snow", "rain")
    nk = len(heights)
    ny, nx = terrain.shape
    q = {n: np.stack([quantize(channels[n][k], quant["floor"], quant["top"]) for k in range(nk)]) for n in names}
    h = np.stack(heights)
    above = h >= terrain[None, :, :]
    any_on = (q["cloud"] > 0) | (q["snow"] > 0) | (q["rain"] > 0)
    keep = np.flatnonzero((any_on & above).ravel())
    rec = np.zeros(len(keep), dtype=VOX2 if rh is not None else VOX1)
    rec["i"] = keep.astype(np.uint32)
    rec["c"] = q["cloud"].ravel()[keep]
    rec["s"] = q["snow"].ravel()[keep]
    rec["r"] = q["rain"].ravel()[keep]
    if rh is not None:
        rec["h"] = np.clip(np.rint(np.stack(rh) * 2.54), 0, 254).astype(np.uint8).ravel()[keep]
    out = {
        "level_height_m": [round(float(np.mean(x)), 1) for x in heights],
        "voxels": len(keep),
        "vox_b64": base64.b64encode(rec.tobytes()).decode(),
    }
    if dbz is not None:      # simulated radar per voxel, same order as the voxels (look3d_extras.dbz_byte)
        out["dbz_b64"] = base64.b64encode(np.stack(dbz).ravel()[keep].tobytes()).decode()
    return out


def cover_on_levels(frac: np.ndarray, pres_hpa: np.ndarray, levels: list[int]) -> np.ndarray:
    """HRRR's cloud cover (n, ny, nx) on its native levels, put on the drawn pressure levels (len(levels), ny, nx):
    each native value goes to the pressure level nearest to it (in log pressure) and the largest one is kept, so no
    cloud layer is lost; a pressure level no native level is nearest to takes its nearest native level's own value.
    Values are always the model's own: nothing is averaged or interpolated."""
    lp, ln = np.log(np.asarray(levels, dtype=float)), np.log(np.asarray(pres_hpa, dtype=float))
    n, ny, nx = ln.shape
    near = np.abs(ln[:, None] - lp[None, :, None, None]).argmin(axis=1)               # native level -> drawn level
    out = np.full((len(lp), ny, nx), -1.0)
    r, c = np.indices((ny, nx))
    for k in range(n):
        out[near[k], r, c] = np.maximum(out[near[k], r, c], frac[k])
    back = np.abs(ln[None] - lp[:, None, None, None]).argmin(axis=1)                  # drawn level -> native level
    return np.clip(np.where(out < 0, np.take_along_axis(np.asarray(frac, dtype=float), back, axis=0), out), 0.0, 1.0)


def pack_cover(cover: np.ndarray, heights: np.ndarray, terrain: np.ndarray) -> dict:
    """The frame's cloud cover for the page: only levels with any, 4 bits a cell (value / 15), row by row, two cells a
    byte (first cell in the high bits). Cells under the ground are 0."""
    q = np.where(heights >= terrain[None], np.rint(cover * 15.0), 0).astype(np.uint8)
    ks = [k for k in range(len(q)) if q[k].any()]
    out = []
    for k in ks:
        a = q[k].ravel()
        a = np.append(a, np.uint8(0)) if len(a) % 2 else a
        out.append(((a[0::2] << 4) | a[1::2]).tobytes())
    return {"levels": ks, "b64": base64.b64encode(b"".join(out)).decode()}


def unpack_cover(d: dict, nk: int, ny: int, nx: int) -> np.ndarray:
    """pack_cover's inverse (0-1), for tests; the page does the same."""
    raw = np.frombuffer(base64.b64decode(d["b64"]), dtype=np.uint8)
    size = (ny * nx + 1) // 2
    out = np.zeros((nk, ny, nx))
    for i, k in enumerate(d["levels"]):
        b = raw[i * size:(i + 1) * size]
        out[k] = np.stack([b >> 4, b & 15], axis=1).ravel()[:ny * nx].reshape(ny, nx) / 15.0
    return out


def decode_voxels(b64: str, with_rh: bool = False) -> np.ndarray:
    return np.frombuffer(base64.b64decode(b64), dtype=VOX2 if with_rh else VOX1)


def scene_header(name: str, lat: float, lon: float, cycle: dt.datetime, cfg: dict, terrain: np.ndarray,
                 grid_lat: float, grid_lon: float) -> dict:
    ny, nx = terrain.shape
    t = np.rint(terrain).astype("<i2")
    return {
        "format": "bluebird-scene-2" if cfg.get("rh_var") else "bluebird-scene-1",
        "record": "uint32 index ((level*ny+row)*nx+col), cloud, snow, rain bytes" + (", RH byte (% x 2.54; over ice below 0 C)" if cfg.get("rh_var") else ""),
        "source": "NOAA HRRR, native 3 km grid, pressure levels",
        "place": {"name": name, "lat": lat, "lon": lon, "grid_lat": round(grid_lat, 4), "grid_lon": round((grid_lon + 180.0) % 360.0 - 180.0, 4)},
        "cycle_utc": cycle.strftime("%Y-%m-%dT%H:%MZ"),
        "nx": nx, "ny": ny, "dx_m": 3000.0,
        "levels_hpa": list(cfg["levels_hpa"]),
        "quant": {**cfg["quant"], "decode": "kg/kg = 10^(log10(floor) + (byte-1)/254 * (log10(top)-log10(floor))); 0 = empty"},
        "terrain_m_b64": base64.b64encode(t.tobytes()).decode(),
        "terrain_max_m": int(t.max()), "terrain_min_m": int(t.min()),
        "frames": [],
    }


# ---- fetching (network) ---------------------------------------------------------------------------------------

def _url(cfg: dict, cycle: dt.datetime, fh: int) -> str:
    h = cfg["hrrr"]
    return f"{h['bucket']}/" + h["prs"].format(ymd=cycle.strftime("%Y%m%d"), hh=cycle.strftime("%H"), fh=fh)


def newest_cycle(cfg: dict, now: dt.datetime, getter=grib.http_get) -> dt.datetime:
    """The newest long cycle whose last wanted hour is already published."""
    base = now.replace(minute=0, second=0, microsecond=0)
    for back in range(30):
        c = base - dt.timedelta(hours=back)
        if c.strftime("%H") not in cfg["hrrr"]["long_cycles"]:
            continue
        try:
            getter(_url(cfg, c, cfg.get("first_hour", 0) + cfg["hours"] - 1) + ".idx")
            return c
        except OSError:
            continue
    raise OSError("no HRRR long cycle with all hours published in the last 30 hours")


def _decode(msg: bytes):
    import eccodes
    gid = eccodes.codes_new_from_message(msg)
    try:
        nx, ny = eccodes.codes_get(gid, "Nx"), eccodes.codes_get(gid, "Ny")
        vals = eccodes.codes_get_values(gid).reshape(ny, nx)
        return gid, vals
    except Exception:
        eccodes.codes_release(gid)
        raise


def _sfc_url(cfg: dict, cycle: dt.datetime, fh: int) -> str:
    return f"{cfg['hrrr']['bucket']}/" + cfg["sfc"]["file"].format(ymd=cycle.strftime("%Y%m%d"), hh=cycle.strftime("%H"), fh=fh)


def _native(cfg: dict, cycle: dt.datetime, fh: int, var: str, getter, crop) -> np.ndarray:
    """One field on HRRR's lowest native levels, cropped."""
    import eccodes
    c = cfg["cover"]
    url = f"{cfg['hrrr']['bucket']}/" + c["file"].format(ymd=cycle.strftime("%Y%m%d"), hh=cycle.strftime("%H"), fh=fh)
    entries = grib.parse_idx(getter(url + ".idx").decode())
    jobs = []
    for n in range(1, int(c["native_levels"]) + 1):
        sel = grib.select(entries, var, f"{n} hybrid level")
        if not sel:
            raise OSError(f"{var} at native level {n} missing from f{fh:02d}")
        jobs.append((url, sel[0]))
    out = []
    for msg in grib.fetch_messages(jobs, workers=8, getter=getter):
        gid, vals = _decode(msg)
        eccodes.codes_release(gid)
        out.append(vals[crop].copy())
    return np.stack(out)


def _boxes(cfg: dict, name: str, lat: float, lon: float, region: bool) -> list[dict]:
    out = [{"key": "local", "name": name, "lat": lat, "lon": lon, "half": int(cfg["box"]["half_cells"]), "stride": 1}]
    if region and cfg.get("region"):
        r = cfg["region"]
        out.append({"key": "region", "name": r["name"], "lat": r["lat"], "lon": r["lon"], "half": int(r["half_cells"]),
                    "stride": int(r["stride"])})
    return out


def _place_sources(cfg: dict, cache_dir: str = "") -> dict:
    """Town, city and road files for the labels. Build-time only (static GitHub files, not weather data, so not
    through bb.net's weather-host governor); a local copy in cache_dir is used when present. Missing = no labels."""
    pc = cfg.get("places")
    if not pc:
        return {}
    out = {}
    for k in ("cities_url", "ne_places_url", "ne_roads_url"):
        local = Path(cache_dir) / pc[k].rsplit("/", 1)[-1] if cache_dir else None
        try:
            out[k] = local.read_text() if local and local.exists() else grib.raw_get(pc[k], timeout=120).decode("utf-8")
        except OSError:
            return {}
    return out


def bake(name: str, lat: float, lon: float, cfg: dict, now: dt.datetime, getter=grib.http_get,
         log=print, region: bool = False, places_cache: str = "", on_frame=None) -> dict:
    """Returns {"local": scene} (and "region" when asked): one pass over the GRIB files serves both boxes.
    on_frame(box_key, fh, sub, levels, frame, terrain), when given, sees each box's native fields for the hour (V1 The
    Column reads its spot's profile there) before the frame is stored."""
    import eccodes

    from bb import look3d_extras as X
    cycle = newest_cycle(cfg, now, getter)
    log(f"cycle {cycle:%Y-%m-%d %HZ}")
    boxes = _boxes(cfg, name, lat, lon, region)
    names = cfg["channels"]
    levels = cfg["levels_hpa"]
    extras = bool(cfg.get("sfc"))
    wind_vars = cfg.get("wind", {}).get("vars", []) if extras else []
    sfc_fields = cfg["sfc"]["fields"] if extras else {}
    first = int(cfg.get("first_hour", 0))
    places_src = _place_sources(cfg, places_cache) if extras else {}
    url0 = _url(cfg, cycle, first)
    sel = grib.select(grib.parse_idx(getter(url0 + ".idx").decode()), "HGT", "surface")
    gid, vals = _decode(grib.fetch_messages([(url0, sel[0])], workers=1, getter=getter)[0])
    lats = eccodes.codes_get_array(gid, "latitudes").reshape(vals.shape)
    lons = eccodes.codes_get_array(gid, "longitudes").reshape(vals.shape)
    eccodes.codes_release(gid)
    for bx in boxes:
        j0, j1, i0, i1 = box_indices(lats, lons, bx["lat"], bx["lon"], bx["half"])
        s = bx["stride"]
        bx["grid"] = (j0, j1, i0, i1)
        bx["terrain"] = vals[j0:j1:s, i0:i1:s].astype(float)
        blat, blon = lats[j0:j1:s, i0:i1:s], lons[j0:j1:s, i0:i1:s]
        ny, nx = bx["terrain"].shape
        sc = scene_header(bx["name"], bx["lat"], bx["lon"], cycle, cfg, bx["terrain"],
                          float(blat[ny // 2, nx // 2]), float(blon[ny // 2, nx // 2]))
        sc["dx_m"] = 3000.0 * s
        if s > 1:
            sc["source"] += f", every {s}th native cell ({3 * s} km apart; sampled, not averaged)"
        if places_src:
            fit = X.grid_fit(blat, blon)
            pc = cfg["places"]
            if bx["key"] == "local":
                sc["places"] = X.local_places(places_src["cities_url"], pc["local_towns"], pc["peaks"], fit, nx, ny)
                lv = pc["local_road_levels"]
            else:
                sc["places"] = X.region_places(places_src["ne_places_url"], pc["region_max_scalerank"], fit, nx, ny)
                hc, hr = fit(lat, lon)
                sc["places"].insert(0, {"name": name, "kind": "home", "c": round(hc, 2), "r": round(hr, 2)})
                lv = pc["region_road_levels"]
            sc["roads"] = X.roads(places_src["ne_roads_url"], lv, fit, nx, ny)
            sc["places_source"] = "Towns: US-Cities-Database (kelvins, GitHub); cities and roads: Natural Earth 1:10m"
        if extras:
            sc["radar_formula"] = ("Simulated from the model's rain, snow and graupel (exponential size spectra,"
                                   " Rayleigh): byte 0 = below -10 dBZ, else dBZ = byte/2 - 10")
            sc["temp_formula"] = "°C = byte/2 - 80; slices: west-east middle row, then south-north middle column"
            sc["radar_check"] = []
        bx["scene"] = sc
    # keep only the rectangle covering every box, so a frame's fields fit in memory
    J0 = min(b["grid"][0] for b in boxes); J1 = max(b["grid"][1] for b in boxes)
    I0 = min(b["grid"][2] for b in boxes); I1 = max(b["grid"][3] for b in boxes)
    for bx in boxes:
        j0, j1, i0, i1 = bx["grid"]
        bx["grid"] = (j0 - J0, j1 - J0, i0 - I0, i1 - I0)
    del lats, lons, vals
    crop = (slice(J0, J1), slice(I0, I1))
    native_hpa = None
    if cfg.get("cover"):
        # Native levels follow the ground's pressure, which moves them by a few hPa over a run (levels drawn are 25 hPa
        # apart), so their pressure is read once. No cover = the scene says thin cloud wasn't looked at.
        try:
            native_hpa = _native(cfg, cycle, first, "PRES", getter, crop) / 100.0
        except OSError as e:
            log(f"cloud cover left out: {e}")
    for fh in range(first, first + cfg["hours"]):
        url = _url(cfg, cycle, fh)
        entries = grib.parse_idx(getter(url + ".idx").decode())
        jobs, keys = [], []
        for lev in levels:
            extra = [cfg["rh_var"], cfg["temp_var"]] if cfg.get("rh_var") else []
            for var in ["HGT"] + extra + [v for vs in names.values() for v in vs] + wind_vars:
                sel = grib.select(entries, var, f"{lev} mb")
                if not sel:
                    raise OSError(f"{var} at {lev} mb missing from f{fh:02d}")
                jobs.append((url, sel[0])); keys.append((lev, var))
        if sfc_fields:
            surl = _sfc_url(cfg, cycle, fh)
            sentries = grib.parse_idx(getter(surl + ".idx").decode())
            for fname, (var, lev) in sfc_fields.items():
                sel = grib.select(sentries, var, lev)
                if not sel:
                    raise OSError(f"{var} at {lev} missing from sfc f{fh:02d}")
                jobs.append((surl, sel[0])); keys.append(("x", fname))
        msgs = grib.fetch_messages(jobs, workers=8, getter=getter)
        fields = {}
        for key, msg in zip(keys, msgs):
            gid, vals = _decode(msg)
            eccodes.codes_release(gid)
            fields[key] = vals[J0:J1, I0:I1].copy()
            del vals
        if native_hpa is not None:
            try:
                cov = cover_on_levels(_native(cfg, cycle, fh, cfg["cover"]["var"], getter, crop), native_hpa, levels)
                fields.update({(lev, "COVER"): cov[k] for k, lev in enumerate(levels)})
            except OSError as e:
                log(f"f{fh:02d} cloud cover left out: {e}")
        for bx in boxes:
            j0, j1, i0, i1 = bx["grid"]
            s = bx["stride"]
            sub = {k: v[j0:j1:s, i0:i1:s] for k, v in fields.items()}
            terrain, scene = bx["terrain"], bx["scene"]
            channels = {n: [sum(sub[(lev, v)] for v in vs) for lev in levels] for n, vs in names.items()}
            heights = [sub[(lev, "HGT")] for lev in levels]
            rh = [rh_over_ice(sub[(lev, cfg["rh_var"])], sub[(lev, cfg["temp_var"])]) for lev in levels] \
                if cfg.get("rh_var") else None
            dbz_bytes = None
            if extras:
                zs = []
                for lev in levels:
                    rho = X.air_density(lev, sub[(lev, cfg["temp_var"])])
                    z = sum(X.species_z(rho, sub[(lev, sp["var"])], sp["n0"], sp["rho"], sp["ice"]) for sp in cfg["radar"].values())
                    zs.append(X.dbz(z))
                above = np.stack(heights) >= terrain[None, :, :]
                dz = np.where(above, np.stack(zs), -99.0)
                dbz_bytes = [X.dbz_byte(dz[k]) for k in range(len(levels))]
            frame = bake_frame(channels, heights, terrain, cfg["quant"], rh, dbz_bytes)
            frame["valid_utc"] = (cycle + dt.timedelta(hours=fh)).strftime("%Y-%m-%dT%H:%MZ")
            frame["fh"] = fh
            if (levels[0], "COVER") in sub:
                frame["cover"] = pack_cover(np.stack([sub[(lev, "COVER")] for lev in levels]), np.stack(heights), terrain)
            if extras:
                w = cfg["wind"]
                ks, wb, wny, wnx = X.wind_bytes([sub[(lev, "UGRD")] for lev in levels], [sub[(lev, "VGRD")] for lev in levels],
                                                int(w["level_step"]), int(w["cell_step"]))
                frame["wind"] = {"levels": ks, "ny": wny, "nx": wnx, "step": int(w["cell_step"]), "b64": wb}
                frame["tslice_b64"] = X.temp_slices([sub[(lev, cfg["temp_var"])] for lev in levels])
                frame["freeze_m_b64"] = X.m_u16(sub[("x", "freeze_m")])
                frame["snow_depth_mm_b64"] = X.mm_u16(sub[("x", "snow_depth_m")])
                frame["snowfall_mm_b64"] = X.mm_u16(sub[("x", "snowfall_m")])
                frame["lightning_b64"] = X.lightning_u16(sub[("x", "lightning")])
                frame["lightning_max"] = round(float(np.max(sub[("x", "lightning")])), 3)
                bx.setdefault("diffs", []).append(X.column_diffs(dz, sub[("x", "refc_dbz")]))
                bx.setdefault("checks", []).append((fh, dz, sub[("x", "refc_dbz")].copy()))
            if on_frame is not None:
                on_frame(bx["key"], fh, sub, levels, frame, terrain)
            scene["frames"].append(frame)
            log(f"{bx['key']} f{fh:02d}: {frame['voxels']} voxels")
    if extras:   # line our radar up with HRRR's own composite, then record how close each hour is
        for bx in boxes:
            off = X.match_offset(bx.get("diffs", []))
            bx["scene"]["radar_offset_db"] = off
            for frame, (fh, dz, refc) in zip(bx["scene"]["frames"], bx.get("checks", [])):
                frame["dbz_b64"] = X.shift_dbz_bytes(frame["dbz_b64"], off)
                chk = X.radar_check(np.where(dz > -50, dz + off, dz), refc)
                chk["fh"] = fh
                bx["scene"]["radar_check"].append(chk)
            bx.pop("checks", None)
            log(f"{bx['key']} radar matched to HRRR composite: shift {off} dB")
    return {bx["key"]: bx["scene"] for bx in boxes}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.look3d")
    ap.add_argument("--name", required=True)
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--hours", type=int, default=0, help="override config hours")
    ap.add_argument("--first", type=int, default=0, help="first forecast hour (to frame an event later in the run)")
    ap.add_argument("--region-out", default="", help="also bake the bigger area (config region) to this file")
    ap.add_argument("--places-cache", default="", help="folder holding local copies of the places files")
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.hours:
        cfg["hours"] = a.hours
    cfg["first_hour"] = a.first
    scenes = bake(a.name, a.lat, a.lon, cfg, dt.datetime.now(dt.UTC), log=lambda s: print(s, file=sys.stderr),
                  region=bool(a.region_out), places_cache=a.places_cache)
    for key, out in (("local", a.out), ("region", a.region_out)):
        if key in scenes:
            Path(out).write_text(json.dumps(scenes[key], separators=(",", ":")))
            print(f"wrote {out} ({Path(out).stat().st_size:,} bytes, {len(scenes[key]['frames'])} frames)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
