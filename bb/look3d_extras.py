"""The add-on layers of the 3D view (step 1 F4, round 4): wind, simulated radar, temperature slices, the 0 °C level,
snow on the ground, lightning, places and roads. Pure functions; bb.look3d fetches the fields and calls these.

Every number is the model's own field or computed here; the page only draws. Units stay SI until the page renders.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import math

import numpy as np

RD = 287.05     # J/(kg K), dry air


def b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode()


# ---- radar --------------------------------------------------------------------------------------------------

def air_density(p_hpa: float, t_k: np.ndarray) -> np.ndarray:
    return p_hpa * 100.0 / (RD * np.asarray(t_k, dtype=float))


def species_z(rho_air: np.ndarray, q: np.ndarray, n0: float, rho_x: float, ice: bool) -> np.ndarray:
    """Equivalent reflectivity factor (mm^6/m^3) of one hydrometeor with an exponential size spectrum (intercept n0,
    m^-4; particle density rho_x, kg/m^3) holding mixing ratio q (kg/kg) in air of density rho_air (kg/m^3)."""
    k = 0.224 * (rho_x / 1000.0) ** 2 if ice else 1.0
    lwc = np.maximum(np.asarray(rho_air, dtype=float) * np.asarray(q, dtype=float), 0.0)
    return 720.0 * k * n0 ** -0.75 * (lwc / (math.pi * rho_x)) ** 1.75 * 1e18


def dbz(z: np.ndarray) -> np.ndarray:
    return 10.0 * np.log10(np.maximum(z, 1e-3))


def dbz_byte(d: np.ndarray) -> np.ndarray:
    """dBZ -> byte: 0 means below -10 dBZ (nothing a radar shows); else round((dBZ + 10) * 2), up to 117 dBZ."""
    d = np.asarray(d, dtype=float)
    return np.where(d < -10.0, 0, np.clip(np.rint((d + 10.0) * 2.0), 1, 255)).astype(np.uint8)


# ---- small grids --------------------------------------------------------------------------------------------

def wind_bytes(u: list[np.ndarray], v: list[np.ndarray], level_step: int, cell_step: int) -> tuple[list[int], str, int, int]:
    """u, v per level (ny, nx) in m/s -> (level indices kept, base64 int8 [level][row][col][u,v], ny', nx')."""
    ks = list(range(0, len(u), level_step))
    a = np.stack([np.stack([u[k][::cell_step, ::cell_step], v[k][::cell_step, ::cell_step]], axis=-1) for k in ks])
    q = np.clip(np.rint(a), -127, 127).astype(np.int8)
    return ks, b64(q), int(q.shape[1]), int(q.shape[2])


def temp_byte(t_k: np.ndarray) -> np.ndarray:
    """K -> byte = round((°C + 80) * 2): -80 °C .. +47.5 °C in half degrees."""
    return np.clip(np.rint((np.asarray(t_k, dtype=float) - 273.15 + 80.0) * 2.0), 0, 255).astype(np.uint8)


def temp_slices(t: list[np.ndarray]) -> str:
    """Two vertical slices through the box centre: west-east along the middle row, then south-north up the middle
    column. Each (levels, n) of bytes (temp_byte)."""
    a = np.stack(t)                  # (nl, ny, nx)
    _, ny, nx = a.shape
    ew = a[:, ny // 2, :]
    ns = a[:, :, nx // 2]
    return b64(np.concatenate([temp_byte(ew).ravel(), temp_byte(ns).ravel()]))


def mm_u16(x_m: np.ndarray) -> str:
    return b64(np.clip(np.rint(np.asarray(x_m, dtype=float) * 1000.0), 0, 65535).astype("<u2"))


def m_u16(x_m: np.ndarray) -> str:
    return b64(np.clip(np.rint(np.asarray(x_m, dtype=float)), 0, 65535).astype("<u2"))


def lightning_u16(x: np.ndarray) -> str:
    return b64(np.clip(np.rint(np.asarray(x, dtype=float) * 100.0), 0, 65535).astype("<u2"))


def radar_check(computed_dbz: np.ndarray, refc: np.ndarray, threshold: float = 10.0) -> dict:
    """How our column-max simulated radar compares with HRRR's own composite reflectivity, where either shows
    something. Recorded in the scene so the page can say how close it is."""
    cmax = np.max(computed_dbz, axis=0)
    on = (cmax >= threshold) | (refc >= threshold)
    if not on.any():
        return {"columns": 0}
    d = cmax[on] - refc[on]
    agree = ((cmax >= threshold) == (refc >= threshold))[on]
    return {"columns": int(on.sum()), "mean_diff_db": round(float(d.mean()), 1),
            "mean_abs_diff_db": round(float(np.abs(d).mean()), 1), "same_echo_share": round(float(agree.mean()), 3),
            "threshold_dbz": threshold}


def column_diffs(computed_dbz: np.ndarray, refc: np.ndarray, threshold: float = 10.0) -> np.ndarray:
    """Column-max simulated radar minus HRRR's composite, in columns where both show an echo."""
    cmax = np.max(computed_dbz, axis=0)
    on = (cmax >= threshold) & (refc >= threshold)
    return cmax[on] - refc[on]


def match_offset(diffs: list[np.ndarray]) -> float:
    """The single dB shift that makes our radar's median match HRRR's own composite over the whole scene. Our size
    spectra are textbook ones, HRRR's microphysics uses others; one shift per scene lines the two up."""
    d = np.concatenate(diffs) if diffs else np.array([])
    return 0.0 if d.size < 50 else round(-float(np.median(d)), 1)


def shift_dbz_bytes(b64s: str, offset_db: float) -> str:
    b = np.frombuffer(base64.b64decode(b64s), dtype=np.uint8)
    d = np.where(b == 0, -99.0, b / 2.0 - 10.0) + offset_db
    return b64(dbz_byte(d))


# ---- places and roads ---------------------------------------------------------------------------------------

def grid_fit(lats: np.ndarray, lons: np.ndarray):
    """Map (lat, lon) to fractional (col, row) on this box's grid, by a quadratic fit to the box's own cell
    coordinates (the model grid is a Lambert projection; over 600 km a quadratic is within a fraction of a cell)."""
    ny, nx = lats.shape
    rr, cc = np.mgrid[0:ny, 0:nx]
    la = lats.ravel(); lo = ((lons.ravel() + 180.0) % 360.0) - 180.0
    la0, lo0 = la.mean(), lo.mean()
    x, y = lo - lo0, la - la0
    A = np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], axis=1)
    kc, *_ = np.linalg.lstsq(A, cc.ravel().astype(float), rcond=None)
    kr, *_ = np.linalg.lstsq(A, rr.ravel().astype(float), rcond=None)

    def f(lat: float, lon: float) -> tuple[float, float]:
        x, y = (((lon + 180.0) % 360.0) - 180.0) - lo0, lat - la0
        v = np.array([1.0, x, y, x * x, x * y, y * y])
        return float(v @ kc), float(v @ kr)
    return f


def _inside(c: float, r: float, nx: int, ny: int, margin: float = 0.0) -> bool:
    return -margin <= c <= nx - 1 + margin and -margin <= r <= ny - 1 + margin


def local_places(cities_csv: str, towns: list, peaks: list, fit, nx: int, ny: int) -> list[dict]:
    rows = {(r["STATE_CODE"], r["CITY"]): r for r in csv.DictReader(io.StringIO(cities_csv))}
    out = []
    for st, city, label in towns:
        r = rows.get((st, city))
        if not r:
            continue
        c, rr = fit(float(r["LATITUDE"]), float(r["LONGITUDE"]))
        if _inside(c, rr, nx, ny):
            out.append({"name": label, "kind": "town", "c": round(c, 2), "r": round(rr, 2)})
    for label, lat, lon, h in peaks:
        c, rr = fit(lat, lon)
        if _inside(c, rr, nx, ny):
            out.append({"name": label, "kind": "peak", "c": round(c, 2), "r": round(rr, 2), "h_m": h})
    return out


def region_places(ne_places_geojson: str, max_rank: int, fit, nx: int, ny: int) -> list[dict]:
    out = []
    for f in json.loads(ne_places_geojson)["features"]:
        p = f["properties"]
        if p.get("scalerank", 99) > max_rank:
            continue
        c, r = fit(p["latitude"], p["longitude"])
        if _inside(c, r, nx, ny, -1.0):
            out.append({"name": p["name"], "kind": "city", "c": round(c, 2), "r": round(r, 2), "rank": p["scalerank"]})
    return sorted(out, key=lambda x: x["rank"])


def road_label(p: dict) -> str:
    n = str(p.get("name") or "").strip()
    if p.get("sov_a3") == "CAN":
        return f"Hwy {n}"
    return {"Interstate": f"I-{n}", "Federal": f"US {n}"}.get(p.get("level"), n)


def roads(ne_roads_geojson: str, levels: list[str], fit, nx: int, ny: int, step_cells: float = 0.25) -> list[dict]:
    """Major roads inside the box as polylines in (col, row). Points closer than step_cells are thinned."""
    out = []
    for f in json.loads(ne_roads_geojson)["features"]:
        p = f["properties"]
        if p.get("sov_a3") not in ("USA", "CAN") or p.get("level") not in levels:
            continue
        g = f["geometry"]
        lines = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
        for line in lines:
            seg: list[list[float]] = []
            for lon, lat in line:
                c, r = fit(lat, lon)
                if _inside(c, r, nx, ny):
                    if not seg or math.hypot(c - seg[-1][0], r - seg[-1][1]) >= step_cells:
                        seg.append([round(c, 2), round(r, 2)])
                else:
                    if len(seg) > 1:
                        out.append({"name": road_label(p), "pts": seg})
                    seg = []
            if len(seg) > 1:
                out.append({"name": road_label(p), "pts": seg})
    return out
