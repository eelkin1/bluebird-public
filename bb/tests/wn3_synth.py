"""An in-memory Zarr v3 store shaped like a WeatherNext 3 summary store, for offline tests.

Synthetic numbers only (no WeatherNext data). Station-head temperature is sharded with a crc32c
shard index; the 0.1° variables use plain zstd chunks; one array is written transposed."""
from __future__ import annotations

import itertools
import json
import struct
import urllib.error
import urllib.parse
from datetime import datetime, timezone

import numcodecs
import numpy as np

from bb import zarr3

ROOT = "https://storage.googleapis.com/weathernext3_statistics_spatial/weathernext_3_0_0_statistics/zarr"
STATS = ["mean", "p10", "p25", "p50", "p75", "p90"]
OFFS = {"mean": 0.0, "p10": -2.0, "p25": -1.0, "p50": 0.0, "p75": 1.0, "p90": 2.0}


def _meta(shape, chunk, dtype, dims, codecs, attrs=None, fill="NaN"):
    return {"zarr_format": 3, "node_type": "array", "shape": list(shape), "data_type": dtype,
            "chunk_grid": {"name": "regular", "configuration": {"chunk_shape": list(chunk)}},
            "chunk_key_encoding": {"name": "default", "configuration": {"separator": "/"}},
            "fill_value": fill, "codecs": codecs, "attributes": attrs or {},
            "dimension_names": list(dims)}


PLAIN = [{"name": "bytes", "configuration": {"endian": "little"}}, {"name": "zstd", "configuration": {"level": 1}}]


def _encode_plain(a: np.ndarray, transpose=None) -> bytes:
    if transpose:
        a = np.transpose(a, transpose)
    return numcodecs.Zstd(level=1).encode(np.ascontiguousarray(a.astype(a.dtype.newbyteorder("<"))).tobytes())


def _pad(block, shape, fill):
    out = np.full(shape, fill, dtype=block.dtype)
    out[tuple(slice(0, n) for n in block.shape)] = block
    return out


def put_array(files, url, data, chunk, dims, attrs=None, shard=None, transpose=None, skip=()):
    dtype = {np.dtype("f4"): "float32", np.dtype("f8"): "float64", np.dtype("i8"): "int64"}[data.dtype]
    fill = "NaN" if data.dtype.kind == "f" else 0
    inner_codecs = ([{"name": "transpose", "configuration": {"order": list(transpose)}}] if transpose else []) + PLAIN
    if shard:
        codecs = [{"name": "sharding_indexed", "configuration": {
            "chunk_shape": list(chunk), "codecs": inner_codecs,
            "index_codecs": [{"name": "bytes", "configuration": {"endian": "little"}}, {"name": "crc32c"}],
            "index_location": "end"}}]
        outer = shard
    else:
        codecs, outer = inner_codecs, chunk
    files[f"{url}/zarr.json"] = json.dumps(_meta(data.shape, outer, dtype, dims, codecs, attrs, fill)).encode()
    fv = np.nan if data.dtype.kind == "f" else 0
    grid = [range(-(-n // c)) for n, c in zip(data.shape, outer)]
    for oidx in itertools.product(*grid):
        if oidx in skip:
            continue
        sl = tuple(slice(i * c, (i + 1) * c) for i, c in zip(oidx, outer))
        block = _pad(data[sl], outer, fv)
        key = "c/" + "/".join(map(str, oidx))
        if not shard:
            files[f"{url}/{key}"] = _encode_plain(block, transpose)
            continue
        per = [o // c for o, c in zip(outer, chunk)]
        body, index = b"", np.full(per + [2], 2**64 - 1, dtype="<u8")
        for iidx in itertools.product(*[range(p) for p in per]):
            isl = tuple(slice(i * c, (i + 1) * c) for i, c in zip(iidx, chunk))
            enc = _encode_plain(block[isl], transpose)
            index[iidx] = (len(body), len(enc))
            body += enc
        raw = index.tobytes()
        files[f"{url}/{key}"] = body + raw + struct.pack("<I", zarr3.crc32c(raw))


def temp_field(nlead, lats, lons):
    """K: 275 K at lead 1, cooling 0.25 K an hour, warmer to the east, cooler to the north."""
    lead = np.arange(1, nlead + 1)[:, None, None]
    return (275.0 - 0.25 * (lead - 1) + 0.5 * (lons[None, None, :] - 281.0) * 10
            - 0.5 * (lats[None, :, None] - 35.8) * 10).astype("f4")


def build(init=datetime(2026, 12, 8, 12, tzinfo=timezone.utc), nlead=48, consolidated=False, skip_temp=(),
          real_layout=False):
    """(files, store_url): a per-init summary store holding one run."""
    from bb import wn3
    url = wn3.store_url(init)
    files: dict[str, bytes] = {}
    lat05 = np.round(np.arange(35.60, 36.25, 0.05), 4)
    lon05 = np.round(np.arange(280.90, 281.40, 0.05), 4)
    lat1 = np.round(np.arange(35.5, 36.35, 0.1), 4)
    lon1 = np.round(np.arange(280.8, 281.5, 0.1), 4)
    put_array(files, f"{url}/lat_0p05", lat05.astype("f8"), (len(lat05),), ["lat_0p05"])
    put_array(files, f"{url}/lon_0p05", lon05.astype("f8"), (len(lon05),), ["lon_0p05"])
    put_array(files, f"{url}/lat_0p1", lat1.astype("f8"), (len(lat1),), ["lat_0p1"])
    put_array(files, f"{url}/lon_0p1", lon1.astype("f8"), (len(lon1),), ["lon_0p1"])
    put_array(files, f"{url}/lead_time", np.arange(1, nlead + 1, dtype="i8"), (nlead,), ["lead_time"],
              attrs={"units": "hours"})
    if real_layout:   # as S13 run 2 found it: a 0-d init_time in "days since <init>"
        files[f"{url}/init_time/zarr.json"] = json.dumps(_meta((), (), "int64", [], PLAIN,
            {"units": f"days since {init:%Y-%m-%d %H:%M:%S}", "calendar": "proleptic_gregorian"}, 0)).encode()
        files[f"{url}/init_time/c"] = _encode_plain(np.array(0, dtype="i8"))
    else:
        hours = int(init.timestamp() // 3600)
        put_array(files, f"{url}/init_time", np.array([hours], dtype="i8"), (1,), ["init_time"],
                  attrs={"units": "hours since 1970-01-01T00:00:00", "calendar": "proleptic_gregorian"})
    t = temp_field(nlead, lat05, lon05)
    for s in STATS:
        for var, extra in (("station_head_temperature_2m", 0.0), ("station_head_dewpoint_temperature_2m", -3.0)):
            if real_layout:   # one lead x the whole grid per chunk, plain zstd
                put_array(files, f"{url}/{var}_{s}", t + OFFS[s] + extra, (1, len(lat05), len(lon05)),
                          ["lead_time", "lat_0p05", "lon_0p05"])
                continue
            put_array(files, f"{url}/{var}_{s}", (t + OFFS[s] + extra)[None], (1, 8, 4, 4),
                      ["init_time", "lead_time", "lat_0p05", "lon_0p05"], shard=(1, 16, 8, 8),
                      skip=skip_temp if var == "station_head_temperature_2m" else ())
        base = {"total_cloud_cover": 0.5, "low_cloud_cover": 0.2, "wind_speed_10m": 3.0,
                "wind_speed_100m": 8.0, "total_precipitation_1hr": 0.0002, "mean_sea_level_pressure": 101500.0,
                "temperature_2m": 276.0}
        spread = {"total_cloud_cover": 0.1, "low_cloud_cover": 0.05, "wind_speed_10m": 0.5,
                  "wind_speed_100m": 1.0, "total_precipitation_1hr": 0.0001, "mean_sea_level_pressure": 100.0,
                  "temperature_2m": 2.0}
        for var, b in base.items():
            v = np.full((nlead, len(lat1), len(lon1)), b + spread[var] * OFFS[s] / 2.0, dtype="f4")
            put_array(files, f"{url}/{var}_{s}", v, (12, 4, 4), ["lead_time", "lat_0p1", "lon_0p1"],
                      transpose=(2, 1, 0) if var == "total_cloud_cover" else None)
    group = {"zarr_format": 3, "node_type": "group", "attributes": {}}
    if consolidated:
        metas = {k[len(url) + 1:-len("/zarr.json")]: json.loads(v) for k, v in files.items()
                 if k.endswith("/zarr.json")}
        group["consolidated_metadata"] = {"kind": "inline", "must_understand": False, "metadata": metas}
    files[f"{url}/zarr.json"] = json.dumps(group).encode()
    return files, url


def build_archive(year, inits, nlead=30):
    """(files, url): a yearly archive store (init x lead x lat x lon, one init x lead per chunk)
    holding station-head temperature for `inits`; each run is 1 K warmer than the one before."""
    from bb import wn3
    url = wn3.archive_url(year, "main")
    files: dict[str, bytes] = {}
    lat05 = np.round(np.arange(35.60, 36.25, 0.05), 4)
    lon05 = np.round(np.arange(280.90, 281.40, 0.05), 4)
    put_array(files, f"{url}/lat_0p05", lat05.astype("f8"), (len(lat05),), ["lat_0p05"])
    put_array(files, f"{url}/lon_0p05", lon05.astype("f8"), (len(lon05),), ["lon_0p05"])
    put_array(files, f"{url}/lead_time", np.arange(1, nlead + 1, dtype="i8"), (nlead,), ["lead_time"],
              attrs={"units": "hours"})
    base = inits[0]
    put_array(files, f"{url}/init_time", np.array([(i - base).total_seconds() // 3600 for i in inits], dtype="i8"),
              (len(inits),), ["init_time"],
              attrs={"units": f"hours since {base:%Y-%m-%d %H:%M:%S}", "calendar": "proleptic_gregorian"})
    t = temp_field(nlead, lat05, lon05)
    for s in ("p10", "p50", "p90"):
        data = np.stack([t + OFFS[s] + n for n in range(len(inits))]).astype("f4")
        put_array(files, f"{url}/station_head_temperature_2m_{s}", data, (1, 1, len(lat05), len(lon05)),
                  ["init_time", "lead_time", "lat_0p05", "lon_0p05"])
    files[f"{url}/zarr.json"] = json.dumps({"zarr_format": 3, "node_type": "group", "attributes": {}}).encode()
    return files, url


def getter_for(files, log=None):
    def get(u, rng=None):
        if log is not None:
            log.append((u, rng))
        if u not in files:
            raise FileNotFoundError(u)
        data = files[u]
        if rng is None:
            return data
        spec = rng.split("=", 1)[1]
        if spec.startswith("-"):
            return data[-int(spec[1:]):]
        a, b = spec.split("-")
        return data[int(a): int(b) + 1]
    return get


class FakeSession:
    """Google's bucket over a store built here: listings, sizes and byte ranges."""

    def __init__(self, files, created):
        self.files, self.created = files, created

    def get(self, url, range_header=None, *, cache=True, **kw):
        if "/storage/v1/b/" in url and "/o/" in url.split("?")[0]:
            obj = urllib.parse.unquote(url.split("/o/", 1)[1].split("?")[0])
            key = ROOT[: -len("weathernext_3_0_0_statistics/zarr")] + obj
            if key not in self.files:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return json.dumps({"size": str(len(self.files[key]))}).encode()
        if "/storage/v1/b/" in url:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            prefix, start = q["prefix"][0], q.get("startOffset", [""])[0]
            names = {k[len(ROOT) - len("weathernext_3_0_0_statistics/zarr"):]
                     for k in self.files}   # object names inside the bucket
            subs, items = set(), []
            for n in sorted(names):
                if not n.startswith(prefix) or n < start:
                    continue
                rest = n[len(prefix):]
                if "/" in rest:
                    subs.add(prefix + rest.split("/", 1)[0] + "/")
                else:
                    items.append({"name": n, "size": "1", "timeCreated": self.created, "updated": self.created})
            return json.dumps({"prefixes": sorted(subs), "items": items}).encode()
        get = getter_for(self.files)
        try:
            return get(url, range_header)
        except FileNotFoundError:
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
