"""The next two hours at one spot: the radar picture carried along its own motion, a hundred slightly different ways.

Each member moves the echoes with its own error in the motion and its own strengthening or weakening, and gives a
wet or dry answer every 2 minutes. Starts, stops, odds and ranges are counted from the members.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from bb.minute import radar as R
from bb.minute.motion import Motion

DRY_DB = -30.0
STEP = 2


def margin(echo: np.ndarray, flag: np.ndarray, wet: dict) -> np.ndarray:
    """How far above the "you'd notice it" line the rate is, in dB of rate; DRY_DB for nothing; NaN unseen."""
    r = R.rate(np.nan_to_num(echo, nan=-99.0), flag)
    line = np.where(flag == R.SNOW, wet["rate_mm_h"]["snow"], wet["rate_mm_h"]["rain"])
    with np.errstate(divide="ignore"):
        m = np.where(r > 0, 10 * np.log10(np.maximum(r, 1e-6) / line), DRY_DB)
    m = np.maximum(m, DRY_DB).astype("f4")
    m[np.isnan(echo)] = np.nan
    return m


def near_max(m: np.ndarray, km: tuple[float, float], near_km: float) -> np.ndarray:
    """The strongest value within near_km of each pixel (unseen pixels are ignored unless all are)."""
    a = np.where(np.isnan(m), -np.inf, m)
    ny, nx = int(near_km / km[0]), int(near_km / km[1])
    out = a.copy()
    for dy in range(-ny, ny + 1):
        for dx in range(-nx, nx + 1):
            if (dy or dx) and (dy * km[0]) ** 2 + (dx * km[1]) ** 2 <= near_km ** 2:
                s = np.full_like(a, -np.inf)
                H, W = a.shape
                s[max(0, -dy):H - max(0, dy), max(0, -dx):W - max(0, dx)] = \
                    a[max(0, dy):H - max(0, -dy), max(0, dx):W - max(0, -dx)]
                np.maximum(out, s, out=out)
    return np.where(np.isneginf(out), np.nan, out).astype("f4")


def _runs(wet: np.ndarray, n: int) -> np.ndarray:
    """Wet scans among the n from each step on; the last n-1 steps can't be judged (0)."""
    c = np.pad(np.cumsum(wet, -1), [(0, 0)] * (wet.ndim - 1) + [(1, 0)])
    out = np.zeros(wet.shape, int)
    k = wet.shape[-1] - n + 1
    out[..., :k] = c[..., n:n + k] - c[..., :k]
    return out


def first_start(wet: np.ndarray, rule: dict) -> np.ndarray:
    """Index of the first step that starts a wet spell (config `start`); -1 for none. The last axis is time."""
    ok = wet & (_runs(wet, int(rule["of"])) >= int(rule["wet_of"]))
    return np.where(ok.any(-1), ok.argmax(-1), -1)


def first_stop(wet: np.ndarray, rule: dict) -> np.ndarray:
    """Index of the first step of dry_min dry minutes; -1 for none."""
    n = int(rule["dry_min"]) // STEP
    k = wet.shape[-1] - n + 1
    ok = np.zeros(wet.shape, bool)
    ok[..., :k] = (_runs(wet, n) == 0)[..., :k]
    return np.where(ok.any(-1), ok.argmax(-1), -1)


@dataclass
class Spread:
    speed_abs: float = 6.0       # km/h, error of the motion that is there even for slow echoes
    speed_frac: float = 0.15     # and its share of the speed
    grow_db: float = 3.0         # dB of rate at one hour; grows with the square root of time


def paths(p0: np.ndarray, mo: Motion, steps: int) -> np.ndarray:
    """Where the air over each spot at step k is now: (spots, steps, 2) km south and east of the box's centre."""
    out = np.empty((len(p0), steps, 2))
    p = p0.astype("f8").copy()
    for k in range(steps):
        out[:, k] = p
        p = p - mo.at(p) * (STEP / 60.0)
    return out


def members(field: np.ndarray, km: tuple[float, float], p0: np.ndarray, mo: Motion, steps: int, sp: Spread,
            n: int, rng: np.random.Generator) -> np.ndarray:
    """Margins (spots, members, steps). Member 0 is the plain extrapolation. NaN beyond the picture."""
    base = paths(p0, mo, steps)
    speed = np.hypot(*np.moveaxis(mo.at(p0), -1, 0)) if mo.known else np.zeros(len(p0))
    sd = np.hypot(sp.speed_abs, sp.speed_frac * speed) if mo.known else np.full(len(p0), 35.0)
    e = rng.standard_normal((1, n, 1, 2)) * sd[:, None, None, None]
    g = rng.standard_normal((1, n, 1)) * sp.grow_db
    e[:, 0], g[:, 0] = 0.0, 0.0
    h = np.arange(steps) * STEP / 60.0
    pos = base[:, None] - e * h[None, None, :, None]
    H, W = field.shape
    j = np.rint(pos[..., 0] / km[0] + (H - 1) / 2).astype(int)
    i = np.rint(pos[..., 1] / km[1] + (W - 1) / 2).astype(int)
    inside = (j >= 0) & (j < H) & (i >= 0) & (i < W)
    v = np.where(inside, field[np.clip(j, 0, H - 1), np.clip(i, 0, W - 1)], np.nan)
    return np.where(v > DRY_DB, v + g * np.sqrt(h)[None, None, :], v)
