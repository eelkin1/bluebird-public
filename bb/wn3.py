"""WeatherNext 3 reader core (Product Document §11 "WeatherNext 3", §24 "WeatherNext 3 data path").

Reads the **free summary store** only (`config/wn3.yaml` `summary`; Requester Pays is off there).
Only the `example-models` environment reaches Google: there the agent proxy adds the service
account's token to requests for storage.googleapis.com, so no key ever sits in a variable or a
file. Everything else reads the compact products this module writes (the `wn3-cache` branch,
segment 4).

- `store_url(init)` / `archive_url(year)`: where a run's store lives.
- `open_point(group, place, variables)`: hourly statistics at the nearest cell (station head at
  0.05°, the rest at 0.1°), on the store's native 1-hour lead axis. Never interpolated.
- `validate(series)`: units, plausible ranges, percentiles in order.
- `encode_product` / `decode_product`: numbers-only int16 arrays in a numpy `.npz` (every key
  `wn3__...`, so every field is tagged as WeatherNext data for `bb wn3 purge`).
- `max_hourly_prob`: the pre-registered K-ville feature (ops/prereg/wn3-entry.md section 3).
"""
from __future__ import annotations

import io
import math
import re
import urllib.error
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np

from bb import config, net, zarr3

GCS = "https://storage.googleapis.com"
_KEY = re.compile(r"^wn3__[a-z0-9_]+$")
_MISSING = -32768
_UNIT_H = {"days": 24.0, "hours": 1.0, "minutes": 1 / 60, "seconds": 1 / 3600,
           "milliseconds": 1 / 3.6e6, "microseconds": 1 / 3.6e9, "nanoseconds": 1 / 3.6e12}


def _cfg() -> dict:
    return config.load("wn3")


# ----- where the data is ------------------------------------------------------------------------
def store_url(init: datetime, cfg: dict | None = None) -> str:
    """"""
    cfg = cfg or _cfg()
    s = cfg["summary"]
    init = init.astimezone(timezone.utc)
    name = s["live_store"].format(ymd=init.strftime("%Y%m%d"), hh=init.strftime("%H"))
    return f"{GCS}/{s['bucket']}/{s['prefix']}/{s['live_dir']}/{name}"


def archive_url(year: int, kind: str = "main", cfg: dict | None = None) -> str:
    cfg = cfg or _cfg()
    s = cfg["summary"]
    if year not in s["archive_years"]:
        raise ValueError(f"no yearly archive for {year} in config/wn3.yaml")
    return f"{GCS}/{s['bucket']}/{s['prefix']}/{year}/{s['archive_stores'][kind]}"


def is_main(init: datetime, cfg: dict | None = None) -> bool:
    return init.astimezone(timezone.utc).hour in (cfg or _cfg())["cycles"]["main_hours_utc"]


def make_getter(session: net.Session | None = None, cfg: dict | None = None):
    """A getter for `bb.zarr3` that reads only the summary bucket and maps 404 to FileNotFoundError."""
    cfg = cfg or _cfg()
    allowed = f"{GCS}/{cfg['summary']['bucket']}/"

    def get(url: str, range_header: str | None = None) -> bytes:
        if not url.startswith(allowed):
            raise PermissionError(f"bb wn3 reads only {allowed}: {url[:80]}")
        s = session or net.default()
        try:
            # Chunks are immutable per init, but zarr.json can change while a run lands: no cache.
            return s.get(url, range_header, cache=not url.endswith("zarr.json"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError(url) from exc
            raise

    return get


def open_store(url: str, getter=None) -> zarr3.Group:
    return zarr3.Group(url, getter or make_getter())


# ----- coordinates ------------------------------------------------------------------------------
def _cf_hours(values: np.ndarray, attrs: dict) -> np.ndarray:
    """Timedelta-like coordinate to float hours (CF `units` attribute, as xarray writes it)."""
    units = str(attrs.get("units", "hours")).split(" since ")[0].strip()
    if units not in _UNIT_H:
        raise zarr3.ZarrError(f"unknown time units {units!r}")
    return values.astype("f8") * _UNIT_H[units]


def _cf_datetimes(values: np.ndarray, attrs: dict) -> list[datetime]:
    units = str(attrs.get("units", ""))
    if " since " not in units:
        raise zarr3.ZarrError(f"time coordinate has no 'since' units: {units!r}")
    step, ref = units.split(" since ", 1)
    ref = ref.strip().replace("T", " ").rstrip("Z").split("+")[0]
    base = datetime.fromisoformat(ref).replace(tzinfo=timezone.utc)
    hours = _cf_hours(np.asarray(values), {"units": step})
    return [base + timedelta(hours=float(h)) for h in np.atleast_1d(hours)]


def nearest_index(coord: np.ndarray, target: float, step: float, *, lon: bool = False) -> int:
    """Index of the nearest cell centre; refuses a point more than half a cell outside the grid."""
    c = np.asarray(coord, dtype="f8")
    if lon:
        target = target % 360.0
        d = np.abs(((c % 360.0) - target + 180.0) % 360.0 - 180.0)
    else:
        d = np.abs(c - target)
    i = int(np.argmin(d))
    if d[i] > step / 2 + 1e-6:
        raise ValueError(f"point {target} is {d[i]:.3f}° from the nearest cell (grid step {step}°)")
    return i


def _kind(var: str, cfg: dict) -> tuple[str, dict]:
    for name, k in cfg["kinds"].items():
        if any(m in var for m in k["match"]):
            return name, k
    raise ValueError(f"no kind for variable {var!r} in config/wn3.yaml")


# ----- point series -----------------------------------------------------------------------------
@dataclass
class PointSeries:
    place: str
    init: datetime
    lead_h: np.ndarray                                  # int hours on the native 1-hour axis
    values: dict[str, np.ndarray] = field(default_factory=dict)   # "<var>_<stat>" -> SI values
    cells: dict[str, tuple[float, float]] = field(default_factory=dict)  # grid -> (lat, lon) used
    partial_stats: bool = False                         # only some statistics were read

    def valid_times(self) -> list[datetime]:
        return [self.init + timedelta(hours=int(h)) for h in self.lead_h]


def open_point(group: zarr3.Group, place: str, variables: list[str] | None = None,
               init: datetime | None = None, cfg: dict | None = None,
               leads: list[int] | None = None, stats: list[str] | None = None) -> PointSeries:
    """Hourly statistics at `place` from an open store. For a yearly archive store (with an
    init dimension), `init` picks the run; a per-init store holds one run."""
    return open_points(group, [place], variables, init, cfg, leads, stats)[place]


def open_points(group: zarr3.Group, places: list[str], variables: list[str] | None = None,
                init: datetime | None = None, cfg: dict | None = None,
                leads: list[int] | None = None, stats: list[str] | None = None) -> dict[str, PointSeries]:
    """`open_point` for several places at once (level 4.4a segment 3, JC-139): with `leads`, each
    global chunk (one lead, one statistic) is fetched once and read at every place's cell."""
    cfg = cfg or _cfg()
    allp = config.load("places")["places"]
    variables = variables or cfg["variables"]["station"] + cfg["variables"]["surface"]
    dims = cfg["dims"]
    lead_arr = group.array(dims["lead"])
    lead_h = _cf_hours(lead_arr.read_all(), lead_arr.attrs)
    if np.any(np.abs(lead_h - np.round(lead_h)) > 1e-6) or np.any(np.diff(lead_h) != 1):
        raise zarr3.ZarrError("lead_time is not a continuous 1-hour axis")
    lead_h = np.round(lead_h).astype(int)
    lead_idx = None
    if leads is not None:
        pos = {int(h): n for n, h in enumerate(lead_h)}
        missing = [h for h in leads if h not in pos]
        if missing:
            raise LookupError(f"lead hours {missing[:5]} are not in this run")
        lead_idx = [pos[h] for h in leads]
        lead_h = np.array(leads, dtype=int)
    init_arr = group.array(dims["init"])
    inits = _cf_datetimes(init_arr.read_all(), init_arr.attrs)
    if init is None:
        if len(inits) != 1:
            raise ValueError("this store holds several runs: name the init")
        k, init = 0, inits[0]
    else:
        init = init.astimezone(timezone.utc)
        if init not in inits:
            raise LookupError(f"run {init:%Y-%m-%d %HZ} is not in this store")
        k = inits.index(init)

    station_vars = set(cfg["variables"]["station"])
    idx_cache: dict[tuple[str, str], tuple[int, int]] = {}
    outs = {pl: PointSeries(pl, init, lead_h, partial_stats=stats is not None) for pl in places}
    for var in variables:
        gname = "station" if var in station_vars else "surface"
        g = cfg["grids"][gname]
        for pl in places:
            if (pl, gname) not in idx_cache:
                lats, lons = group.array(g["lat"]).read_all(), group.array(g["lon"]).read_all()
                i = nearest_index(lats, allp[pl]["lat"], g["step_deg"])
                j = nearest_index(lons, allp[pl]["lon"], g["step_deg"], lon=True)
                idx_cache[(pl, gname)] = (i, j)
                outs[pl].cells[gname] = (float(lats[i]), float(lons[j]))
        for stat in stats or cfg["summary"]["stats"]:
            name = cfg["summary"]["stat_name"].format(var=var, stat=stat)
            arr = group.array(name)
            if dims["lead"] not in arr.dims or g["lat"] not in arr.dims or g["lon"] not in arr.dims:
                raise zarr3.ZarrError(f"{name}: dimensions {arr.dims} lack lead/lat/lon")
            for d in arr.dims:
                if d not in (g["lat"], g["lon"], dims["lead"], dims["init"]):
                    raise zarr3.ZarrError(f"{name}: unexpected dimension {d!r}")

            def sel(pl, lead):
                i, j = idx_cache[(pl, gname)]
                return tuple({g["lat"]: i, g["lon"]: j, dims["lead"]: lead, dims["init"]: k}[d] for d in arr.dims)

            if lead_idx is None:
                vals = {pl: arr.read(sel(pl, slice(None))).astype("f8") for pl in places}
            else:
                got: dict[str, list[float]] = {pl: [] for pl in places}
                for li in lead_idx:              # lead outer, place inner: one chunk fetch per lead
                    for pl in places:
                        got[pl].append(float(arr.read(sel(pl, li))))
                vals = {pl: np.array(v) for pl, v in got.items()}
            for pl in places:
                if vals[pl].shape != lead_h.shape:
                    raise zarr3.ZarrError(f"{name}: {vals[pl].shape} values for {lead_h.size} leads")
                outs[pl].values[f"{var}_{stat}"] = vals[pl]
    return outs


def subset_leads(s: PointSeries, leads: list[int]) -> PointSeries:
    """The same series cut to `leads` (each must be in it)."""
    pos = {int(h): n for n, h in enumerate(s.lead_h)}
    missing = [h for h in leads if h not in pos]
    if missing:
        raise LookupError(f"lead hours {missing[:5]} are not in this series")
    ix = [pos[h] for h in leads]
    return PointSeries(s.place, s.init, np.array(leads, dtype=int), {k: v[ix] for k, v in s.values.items()},
                       dict(s.cells), partial_stats=True)


# ----- checks -----------------------------------------------------------------------------------
def validate(series: PointSeries, cfg: dict | None = None) -> list[str]:
    """Problems found (empty list = clean). NaN is allowed only past a variable's last value."""
    cfg = cfg or _cfg()
    problems: list[str] = []
    stats = cfg["summary"]["stats"]
    variables = sorted({k.rsplit("_", 1)[0] for k in series.values})
    tol = float(cfg["percentile_tolerance"])
    for var in variables:
        _, kind = _kind(var, cfg)
        lo, hi = kind["range"]
        for stat in stats:
            v = series.values.get(f"{var}_{stat}")
            if v is None:
                if not series.partial_stats:
                    problems.append(f"{var}_{stat}: missing")
                continue
            fin = np.isfinite(v)
            if fin.any():
                last = int(np.nonzero(fin)[0][-1])
                if not fin[: last + 1].all():
                    problems.append(f"{var}_{stat}: gaps inside the forecast")
                bad = (v[fin] < lo) | (v[fin] > hi)
                if bad.any():
                    problems.append(f"{var}_{stat}: {int(bad.sum())} values outside [{lo}, {hi}]")
            else:
                problems.append(f"{var}_{stat}: no values")
        pct = [series.values[f"{var}_{s}"] for s in stats
               if s.startswith("p") and f"{var}_{s}" in series.values]
        if len(pct) >= 2:
            m = np.vstack(pct)
            ok = np.isfinite(m).all(axis=0)
            if ok.any() and (np.diff(m[:, ok], axis=0) < -tol).any():
                problems.append(f"{var}: percentiles out of order")
    return problems


# ----- compact products -------------------------------------------------------------------------
def encode_product(series: PointSeries, cfg: dict | None = None) -> bytes:
    """Numbers-only int16 product for one run and place (no strings anywhere)."""
    cfg = cfg or _cfg()
    arrays = {
        "wn3__init_unix_s": np.array([int(series.init.timestamp())], dtype="i8"),
        "wn3__lead_h": series.lead_h.astype("i2"),
    }
    for gname, (la, lo) in series.cells.items():
        arrays[f"wn3__cell_{gname}_e6"] = np.array([round(la * 1e6), round(lo * 1e6)], dtype="i8")
    for key, v in series.values.items():
        _, kind = _kind(key, cfg)
        q = np.round((v - kind["offset"]) / kind["scale"])
        if np.nanmax(np.abs(q), initial=0) > 32767:
            raise ValueError(f"{key}: value does not fit the int16 scale")
        arrays[f"wn3__{key}"] = np.where(np.isfinite(q), q, _MISSING).astype("i2")
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()


def decode_product(data: bytes, place: str = "", cfg: dict | None = None) -> PointSeries:
    """Read a product back, refusing anything that is not a plain WeatherNext number array."""
    cfg = cfg or _cfg()
    with np.load(io.BytesIO(data), allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    for k, a in arrays.items():
        if not _KEY.match(k):
            raise ValueError(f"unexpected key in product: {k[:40]!r}")
        if a.dtype not in (np.dtype("i2"), np.dtype("i8")):
            raise ValueError(f"{k}: dtype {a.dtype} is not allowed (numbers only)")
    init = datetime.fromtimestamp(int(arrays.pop("wn3__init_unix_s")[0]), tz=timezone.utc)
    lead_h = arrays.pop("wn3__lead_h").astype(int)
    s = PointSeries(place, init, lead_h)
    for k in [k for k in arrays if k.startswith("wn3__cell_")]:
        la, lo = arrays.pop(k)
        s.cells[k[len("wn3__cell_"):-len("_e6")]] = (la / 1e6, lo / 1e6)
    for k, q in arrays.items():
        key = k[len("wn3__"):]
        _, kind = _kind(key, cfg)
        v = q.astype("f8") * kind["scale"] + kind["offset"]
        s.values[key] = np.where(q == _MISSING, np.nan, v)
    stats = cfg["summary"]["stats"]
    variables = {k.rsplit("_", 1)[0] for k in s.values}
    s.partial_stats = any(f"{v}_{st}" not in s.values for v in variables for st in stats)
    return s


# ----- the pre-registered K-ville feature (ops/prereg/wn3-entry.md section 3) ------------------
def _phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def hourly_prob(p10: float, p50: float, p90: float, h32_k: float, h31_k: float, w32: float,
                sigma_floor_k: float, z90: float) -> float:
    sigma = max((p90 - p10) / (2.0 * z90), sigma_floor_k)
    return w32 * _phi((h32_k - p50) / sigma) + (1.0 - w32) * _phi((h31_k - p50) / sigma)


def max_hourly_prob(series: PointSeries, start: datetime, end: datetime, *, h32_k: float,
                    h31_k: float, w32: float, var: str = "station_head_temperature_2m",
                    cfg: dict | None = None) -> float | None:
    """Largest hourly P(below the line) for valid hours start..end inclusive; None unless every
    hour in the window is in the run (no interpolation, no partial windows)."""
    cfg = cfg or _cfg()
    k = cfg["kville"]
    times = series.valid_times()
    want, t = [], start
    while t <= end:
        want.append(t)
        t += timedelta(hours=1)
    pos = {tt: n for n, tt in enumerate(times)}
    if not want or any(w not in pos for w in want):
        return None
    probs = []
    for w in want:
        n = pos[w]
        p10, p50, p90 = (series.values[f"{var}_{s}"][n] for s in ("p10", "p50", "p90"))
        if not all(math.isfinite(x) for x in (p10, p50, p90)):
            return None
        probs.append(hourly_prob(p10, p50, p90, h32_k, h31_k, w32, k["sigma_floor_k"], k["z90"]))
    return max(probs)
