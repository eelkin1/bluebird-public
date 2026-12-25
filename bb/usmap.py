"""Which of the lower 48 states a point is in (level D2): the town formulas were tested there and nowhere else."""

from __future__ import annotations

import functools
import gzip
import json

import numpy as np

from bb import config

SHORE_KM = 5.0          # the outlines are drawn about 1 km coarse: a harbour town just off the line still belongs to its state


@functools.lru_cache(maxsize=1)
def _map() -> tuple[list[tuple[str, np.ndarray]], list[np.ndarray]]:
    d = json.loads(gzip.decompress((config.ROOT / "data/town/states.json.gz").read_bytes()))
    return [(s, np.array(r)) for s, rs in d["states"].items() for r in rs], [np.array(r) for r in d["abroad"]]


def _inside(ring: np.ndarray, lat: float, lon: float) -> bool:
    x, y = ring[:, 0], ring[:, 1]
    x2, y2 = np.roll(x, -1), np.roll(y, -1)
    cross = (y > lat) != (y2 > lat)
    if not cross.any():
        return False
    at = x[cross] + (lat - y[cross]) * (x2[cross] - x[cross]) / (y2[cross] - y[cross])
    return bool((at > lon).sum() % 2)


@functools.lru_cache(maxsize=512)
def state(lat: float, lon: float) -> str | None:
    states, abroad = _map()
    for s, r in states:
        if _inside(r, lat, lon):
            return s
    if any(_inside(r, lat, lon) for r in abroad):
        return None
    k = np.cos(np.radians(lat))
    d, s = min((float(np.min(np.hypot((r[:, 0] - lon) * k, r[:, 1] - lat))) * 111.2, s) for s, r in states)
    return s if d <= SHORE_KM else None
