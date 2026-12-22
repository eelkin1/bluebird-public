"""GRIB2 by byte range: read a wgrib2-style .idx, fetch only the messages needed, decode a point.

NOAA's AWS buckets publish a `.idx` next to every GRIB2 file. Each line is
`num:offset:d=YYYYMMDDHH:VAR:level:forecast:extra...`; a message runs from its offset to the
next line's offset (the last one to the end of the file). Fetching just those ranges keeps a
point pull to a few megabytes per field instead of hundreds per file.

Point values are the nearest grid point (ecCodes find_nearest), never interpolated in space
or time. Values stay in the units the file carries (SI for NOAA GRIB2: kelvin, m/s, ...).
"""

from __future__ import annotations

import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

USER_AGENT = "Bluebird/0.1 (personal weather desk)"


@dataclass(frozen=True)
class IdxEntry:
    num: int
    offset: int
    end: int | None  # inclusive last byte; None = to end of file
    date: str
    var: str
    level: str
    forecast: str
    extra: str

    @property
    def nbytes(self) -> int | None:
        return None if self.end is None else self.end - self.offset + 1

    def range_header(self) -> str:
        return f"bytes={self.offset}-" if self.end is None else f"bytes={self.offset}-{self.end}"


def parse_idx(text: str) -> list[IdxEntry]:
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(":")
        if len(parts) < 6:
            raise ValueError(f"bad idx line: {line[:80]}")
        num = int(parts[0].split(".")[0])
        rows.append((num, int(parts[1]), parts[2].removeprefix("d="), parts[3], parts[4], parts[5],
                     ":".join(parts[6:])))
    out = []
    for i, (num, off, date, var, level, fc, extra) in enumerate(rows):
        nxt = rows[i + 1][1] if i + 1 < len(rows) else None
        if nxt is not None and nxt <= off:
            raise ValueError(f"idx offsets not increasing at message {num}")
        out.append(IdxEntry(num, off, None if nxt is None else nxt - 1, date, var, level, fc, extra))
    return out


def select(entries: list[IdxEntry], var: str, level: str, extra: str | None = None) -> list[IdxEntry]:
    return [e for e in entries
            if e.var == var and e.level == level and (extra is None or e.extra == extra)]


def http_get(url: str, range_header: str | None = None, timeout: float | None = None) -> bytes:
    """Governed GET (bb.net: rate limits, retries, gaps, per-run cache). Every fetcher's
    default getter."""
    from bb import net
    return net.default().get(url, range_header, timeout=timeout)


def raw_get(url: str, range_header: str | None = None, timeout: float = 30.0) -> bytes:
    """Ungoverned GET, kept for the level 1.6 spike probes that measure raw rate limits."""
    headers = {"User-Agent": USER_AGENT}
    if range_header:
        headers["Range"] = range_header
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https hosts)
        return resp.read()


def fetch_one(job: tuple[str, IdxEntry], getter=http_get, retries: int = 2) -> bytes:
    """One byte range, checked to be a whole GRIB message; network errors retry."""
    url, e = job
    for attempt in range(retries + 1):
        try:
            data = getter(url, e.range_header())
            if e.nbytes is not None and len(data) != e.nbytes:
                raise OSError(f"short read {len(data)}/{e.nbytes}")
            if data[:4] != b"GRIB":
                raise OSError("range did not start at a GRIB message")
            return data
        except OSError as exc:
            from bb import net
            if attempt == retries or isinstance(exc, (net.Throttled, net.BudgetSpent)):
                raise
            time.sleep(0.5 * (attempt + 1))
    raise AssertionError("unreachable")


def fetch_messages(jobs: list[tuple[str, IdxEntry]], workers: int = 8, getter=http_get,
                   retries: int = 2) -> list[bytes]:
    """Fetch (url, entry) byte ranges in parallel; results keep the order of `jobs`."""

    def one(job: tuple[str, IdxEntry]) -> bytes:
        return fetch_one(job, getter, retries)

    if workers <= 1:
        return [one(j) for j in jobs]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, jobs))


@dataclass(frozen=True)
class PointValue:
    value: float
    grid_lat: float
    grid_lon: float
    distance_km: float
    short_name: str
    units: str
    valid: str  # YYYYMMDDHHMM UTC
    step_end_h: int | None = None


_NEAREST: dict[tuple[str, float, float], tuple[int, float, float, float]] = {}


def _nearest(eccodes, gid, lat: float, lon: float) -> tuple[int, float, float, float]:
    """Nearest grid point (index, lat, lon, km), cached per grid geometry and point.

    find_nearest computes every grid point's coordinates (about 2 s on the 3.7 M-point NBM
    grid); the cache keys on the grid section's checksum so each grid pays that once.
    """
    key = (str(eccodes.codes_get(gid, "md5GridSection")), lat, lon)
    if key not in _NEAREST:
        n = eccodes.codes_grib_find_nearest(gid, lat, lon)[0]
        glon = float(n.lon) - 360.0 if n.lon > 180 else float(n.lon)
        _NEAREST[key] = (value_index(eccodes, gid, int(n.index)), float(n.lat), glon, float(n.distance))
    return _NEAREST[key]


def alt_row_index(index: int, nx: int) -> int:
    """File position of grid point `index` (row-major, all rows west to east) when every
    second row is stored east to west (boustrophedon): row 0 forward, row 1 reversed, ..."""
    row, col = divmod(index, nx)
    return index if row % 2 == 0 else row * nx + (nx - 1 - col)


def value_index(eccodes, gid, index: int) -> int:
    """Where the nearest point's value sits in the values array.

    eccodes' nearest-point index follows the grid geometry, but on grids with
    alternativeRowScanning = 1 (NBM core files) the values array keeps the file's order, with
    every odd row reversed. Reading values[index] there returns a point from the far side of
    the grid on odd rows (found in level 2.3: Duke read 15 °C when KRDU read -2 °C).
    """
    try:
        alt = int(eccodes.codes_get(gid, "alternativeRowScanning"))
    except Exception:  # noqa: BLE001  (key absent on grids that can't alternate)
        alt = 0
    if not alt:
        return index
    if int(eccodes.codes_get(gid, "iScansNegatively")) or not int(eccodes.codes_get(gid, "jScansPositively")):
        raise ValueError("alternative row scanning with this scan direction is not handled")
    return alt_row_index(index, int(eccodes.codes_get(gid, "Nx")))


def point_value(message: bytes, lat: float, lon: float) -> PointValue:
    import eccodes  # imported lazily: the native library is only needed for GRIB work

    gid = eccodes.codes_new_from_message(message)
    try:
        index, glat, glon, km = _nearest(eccodes, gid, lat, lon)
        value = float(eccodes.codes_get_double_element(gid, "values", index))
        vdate = eccodes.codes_get(gid, "validityDate")
        vtime = eccodes.codes_get(gid, "validityTime")
        try:
            step_end = int(eccodes.codes_get(gid, "endStep"))
        except Exception:  # noqa: BLE001
            step_end = None
        return PointValue(
            value=value, grid_lat=glat, grid_lon=glon, distance_km=km,
            short_name=str(eccodes.codes_get(gid, "shortName")),
            units=str(eccodes.codes_get(gid, "units")),
            valid=f"{vdate:08d}{vtime:04d}",
            step_end_h=step_end,
        )
    finally:
        eccodes.codes_release(gid)


def fetch_text_many(urls: list[str], workers: int = 8, getter=http_get) -> list[str]:
    if workers <= 1:
        return [getter(u, None).decode() for u in urls]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return [b.decode() for b in pool.map(lambda u: getter(u, None), urls)]
