"""How the echoes are moving: small windows of the radar picture matched between scans, then smoothed.

Each window's match is the peak of a normalised cross-correlation. A window with too little echo or a poor match
is left out. `Motion.at` blends the windows near a point with the whole box's motion; it answers in km/h, (south, east).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

FLOOR_DBZ, TOP_DBZ = 5.0, 50.0
MIN_ECHO, MIN_MATCH = 0.02, 0.35


def picture(echo: np.ndarray) -> np.ndarray:
    """dBZ above a floor; nothing and "radar can't see" are both 0."""
    return np.clip(np.nan_to_num(echo, nan=-99.0) - FLOOR_DBZ, 0.0, TOP_DBZ - FLOOR_DBZ).astype("f4")


def _match(t: np.ndarray, s: np.ndarray) -> tuple[float, float, float] | None:
    """Where template t sits inside the larger search area s: (row, col, correlation), to a fraction of a pixel."""
    n = t.size
    t0 = t - t.mean()
    e = float((t0 ** 2).sum())
    if e <= 0:
        return None
    shape = s.shape
    c = np.fft.irfft2(np.fft.rfft2(s) * np.conj(np.fft.rfft2(t0, shape)), shape)
    my, mx = s.shape[0] - t.shape[0] + 1, s.shape[1] - t.shape[1] + 1
    c = c[:my, :mx]

    def boxsum(a: np.ndarray) -> np.ndarray:
        i = np.pad(a.astype("f8").cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        h, w = t.shape
        return i[h:, w:] - i[:-h, w:] - i[h:, :-w] + i[:-h, :-w]
    var = boxsum(s ** 2) - boxsum(s) ** 2 / n
    c = c / np.sqrt(np.maximum(var, 1e-3 * e) * e)
    y, x = np.unravel_index(int(c.argmax()), c.shape)
    if y in (0, my - 1) or x in (0, mx - 1):
        return None                      # the best match is at the speed limit: not believed

    def sub(a, b, d):
        q = a - 2 * b + d
        return 0.0 if q >= 0 else float(np.clip(0.5 * (a - d) / q, -0.5, 0.5))
    return (y + sub(c[y - 1, x], c[y, x], c[y + 1, x]), x + sub(c[y, x - 1], c[y, x], c[y, x + 1]), float(c[y, x]))


@dataclass
class Motion:
    pos: np.ndarray = field(default_factory=lambda: np.zeros((0, 2)))     # km south, km east of the box's centre
    vel: np.ndarray = field(default_factory=lambda: np.zeros((0, 2)))     # km/h south, km/h east
    wt: np.ndarray = field(default_factory=lambda: np.zeros(0))
    mean: np.ndarray = field(default_factory=lambda: np.zeros(2))
    smooth_km: float = 60.0
    prior: float = 0.15

    @property
    def known(self) -> bool:
        return len(self.wt) > 0

    def at(self, p: np.ndarray) -> np.ndarray:
        """Velocity at each point of p (n, 2)."""
        p = np.atleast_2d(p)
        if not self.known:
            return np.zeros_like(p, dtype="f8")
        d2 = ((p[:, None, :] - self.pos[None]) ** 2).sum(-1)
        k = self.wt * np.exp(-0.5 * d2 / self.smooth_km ** 2)
        return (k @ self.vel + self.prior * self.mean) / (k.sum(1, keepdims=True) + self.prior)


def pair(a: np.ndarray, b: np.ndarray, minutes: float, km: tuple[float, float], c: dict) -> list[tuple]:
    """Matches between two pictures `minutes` apart: (y km, x km, v south, v east, weight)."""
    w, st = int(c["window_px"]), int(c["stride_px"])
    m = [int(np.ceil(c["max_kmh"] * minutes / 60.0 / k)) for k in km]
    H, W = a.shape
    pad = np.pad(b, ((m[0], m[0]), (m[1], m[1])))
    out = []
    for y in range(0, H - w + 1, st):
        for x in range(0, W - w + 1, st):
            t = a[y:y + w, x:x + w]
            share = float((t > 0).mean())
            if share < MIN_ECHO:
                continue
            r = _match(t, pad[y:y + w + 2 * m[0], x:x + w + 2 * m[1]])
            if r is None or r[2] < MIN_MATCH:
                continue
            dy, dx = r[0] - m[0], r[1] - m[1]
            out.append(((y + w / 2 - H / 2) * km[0], (x + w / 2 - W / 2) * km[1],
                        dy * km[0] * 60 / minutes, dx * km[1] * 60 / minutes, r[2] ** 2 * min(1.0, share / 0.2)))
    return out


def estimate(pics: list[tuple[float, np.ndarray]], km: tuple[float, float], c: dict) -> Motion:
    """pics: [(minutes before now, picture)], newest first. Matches newest with each earlier step in turn."""
    rows = []
    for (m1, new), (m0, old) in zip(pics, pics[1:]):
        rows += pair(old, new, m0 - m1, km, c)
    if not rows:
        return Motion()
    r = np.array(rows)
    med = np.array([_wmedian(r[:, 2], r[:, 4]), _wmedian(r[:, 3], r[:, 4])])
    ok = np.hypot(r[:, 2] - med[0], r[:, 3] - med[1]) <= 45.0        # a window matched to the wrong cell
    r = r[ok] if ok.any() else r
    mean = (r[:, 2:4] * r[:, 4:5]).sum(0) / r[:, 4].sum()
    return Motion(r[:, :2], r[:, 2:4], r[:, 4], mean, float(c["smooth_km"]), float(c["prior_weight"]))


def _wmedian(v: np.ndarray, w: np.ndarray) -> float:
    i = np.argsort(v)
    cw = np.cumsum(w[i])
    return float(v[i][np.searchsorted(cw, cw[-1] / 2)])
