"""Lightning near the spot, from two MRMS grids on the same 0.01 degree mesh as the radar.

  NLDN_CG_005min_AvgDensity   ground strikes in the last 5 minutes (the national ground network)
  LightningProbabilityNext30minGrid   NOAA's own chance of a ground strike in the next 30 minutes

Ground strikes, not flashes inside clouds: that is what the 6-mile shelter rule and a person outside care about, and
the ground network places a strike far better than the satellite's 8 km pixels.
"""

from __future__ import annotations

import numpy as np

from bb.minute import radar as R

STRIKES, CHANCE = "NLDN_CG_005min_AvgDensity_00.00", "LightningProbabilityNext30minGrid_scale_1"
POINTS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")


def offsets(shape: tuple[int, int], km: tuple[float, float]) -> tuple[np.ndarray, np.ndarray]:
    H, W = shape
    return ((np.arange(H) - (H - 1) / 2) * km[0])[:, None], ((np.arange(W) - (W - 1) / 2) * km[1])[None, :]


def nearest(strikes: np.ndarray, km: tuple[float, float]) -> dict | None:
    """The closest strike: {km, toward (compass word), n (pixels struck within 40 km)}; None when there is none."""
    y, x = offsets(strikes.shape, km)
    d = np.where(strikes > 0, np.hypot(y, x), np.inf)
    j, i = np.unravel_index(int(d.argmin()), d.shape)
    if not np.isfinite(d[j, i]):
        return None
    ang = np.degrees(np.arctan2(float(x[0, i]), -float(y[j, 0]))) % 360
    return {"km": round(float(d[j, i]), 1), "toward": POINTS[int((ang + 22.5) // 45) % 8], "n": int((d <= 40).sum())}


def chance(grid: np.ndarray, km: tuple[float, float], near_km: float) -> float | None:
    """NOAA's highest 30-minute chance within near_km, 0 to 1; None where the product has no number."""
    y, x = offsets(grid.shape, km)
    g = grid[(np.hypot(y, x) <= near_km)]
    g = g[(g >= 0) & (g <= 100)]
    return round(float(g.max()) / 100, 2) if g.size else 0.0


def fill(product: str) -> float:
    return -1.0 if product == STRIKES else -99900.0


def read(blob: bytes, product: str, box: R.Box) -> np.ndarray:
    return R.crop(R.decode(blob), box, fill(product))
