"""The radar map's pictures: the national scan as a few steps of strength, cut round one place, and its last hour as one document.

One byte a cell: 0 nothing falls, 1 the radar doesn't see there, then 2 x step for rain and 2 x step + 1 for snow, step 1 the lightest
(`steps` in config/minute.yaml, dBZ). A cell is `every` radar pixels each way and shows the strongest of them, so a small shower is never lost.
Every picture is a scan as it was made: nothing is drawn between two scans.
"""

from __future__ import annotations

import base64
import datetime as dt
import gzip

import numpy as np

from bb.minute import radar as R

UNSEEN = 1


def codes(z: np.ndarray, f: np.ndarray, c: dict) -> np.ndarray:
    """Strength in dBZ and what reaches the ground -> one byte a pixel."""
    step = 1 + np.digitize(z, c["steps"]).astype("u1")
    out = np.where((f > 0) & (z > R.NO_ECHO), 2 * step + (f == R.SNOW), 0).astype("u1")
    out[(f <= R.NO_COVER) | (z <= -900)] = UNSEEN
    return out


def coarse(a: np.ndarray, every: int) -> np.ndarray:
    j, i = a.shape[0] // every, a.shape[1] // every
    return a[:j * every, :i * every].reshape(j, every, i, every).max((1, 3))


def corner(lat: float, lon: float, c: dict) -> tuple[int, int, int, int]:
    """(row, column, rows, columns) of a place's map on the coarse national grid; the row and column may lie off it."""
    e, half = c["every"], c["half_deg"]
    j, i = R.pixel(lat, lon)
    hj, hi = (round(h / R.STEP / e) for h in half)
    return j // e - hj, i // e - hi, 2 * hj + 1, 2 * hi + 1


def cut(grid: np.ndarray, lat: float, lon: float, c: dict) -> np.ndarray:
    """A place's map out of the coarse national grid; past its edge the radar doesn't see."""
    j, i, nj, ni = corner(lat, lon, c)
    out = np.full((nj, ni), UNSEEN, "u1")
    a, b, p, q = max(0, j), min(grid.shape[0], j + nj), max(0, i), min(grid.shape[1], i + ni)
    if a < b and p < q:
        out[a - j:b - j, p - i:q - i] = grid[a:b, p:q]
    return out


def piece(grid: np.ndarray, lat: float, lon: float, c: dict, fill: float) -> np.ndarray:
    """The radar's own pixels under a place's map, for a server that doesn't keep the whole country."""
    e, (j, i, nj, ni) = c["every"], corner(lat, lon, c)
    j, i, nj, ni = j * e, i * e, nj * e, ni * e
    out = np.full((nj, ni), fill, "f4")
    a, b, p, q = max(0, j), min(grid.shape[0], j + nj), max(0, i), min(grid.shape[1], i + ni)
    if a < b and p < q:
        out[a - j:b - j, p - i:q - i] = grid[a:b, p:q]
    return out


def edges(lat: float, lon: float, c: dict) -> dict:
    """Where the map lies: its northwest corner, the size of a cell and how many there are, in degrees."""
    j, i, nj, ni = corner(lat, lon, c)
    size = round(R.STEP * c["every"], 4)
    return {"west": round(R.LON1 - R.STEP / 2 + i * size, 4), "north": round(R.LAT1 + R.STEP / 2 - j * size, 4), "cell": size, "nx": ni, "ny": nj}


def keep(times: list[dt.datetime], c: dict) -> list[dt.datetime]:
    """The scans a loop shows: the newest, and before it one every `loop_step_min`, for `loop_min`."""
    times, out = sorted(times), []
    for t in reversed(times):
        if times[-1] - t <= dt.timedelta(minutes=c["loop_min"]) and (not out or out[-1] - t >= dt.timedelta(minutes=c["loop_step_min"])):
            out.append(t)
    return out[::-1]


def pack(place: str, lat: float, lon: float, tz: str, scans: list[tuple[dt.datetime, np.ndarray]], c: dict) -> dict:
    """The document a page draws: `gz` is every scan's cells one after the other, oldest first, north to south."""
    raw = b"".join(a.astype("u1").tobytes() for _, a in scans)
    return {"kind": "radar", "v": 1, "place": place, "lat": lat, "lon": lon, "tz": tz, **edges(lat, lon, c), "steps": list(c["steps"]),
            "at": [f"{t:%Y-%m-%dT%H:%M:%SZ}" for t, _ in scans], "gz": base64.b64encode(gzip.compress(raw, 6, mtime=0)).decode()}
