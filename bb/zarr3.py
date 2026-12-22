"""A minimal Zarr v3 reader over HTTPS byte ranges (WeatherNext 3 stores; Product Document §24).

Bluebird keeps its dependencies lean (numpy and numcodecs; no xarray, zarr or obstore), as the
WeatherBench 2 reader in `bb/btecmwf.py` does for Zarr v2. This module reads exactly what the
WeatherNext summary stores need and refuses anything else loudly:

- array metadata from `zarr.json` (or a group's `consolidated_metadata`);
- regular chunk grids; chunk keys in the `default` (`c/0/1`) or `v2` (`0.1`) encoding;
- codecs: `transpose`, `bytes` (endianness), `sharding_indexed` (index at the start or end, with
  `bytes` + optional `crc32c` index codecs), then `zstd`, `gzip`, `blosc`, `crc32c`;
- a missing chunk reads as the fill value (Zarr's rule).

`getter(url, range_header=None) -> bytes` is injected, so tests run offline against an
in-memory store and live runs use `bb.net`'s governed session. A 404 on a chunk must raise
`FileNotFoundError` (the live getter maps it); anything else propagates.

Selections are per-dimension ints or `slice(start, stop)` (step 1). Nothing is interpolated.
"""
from __future__ import annotations

import itertools
import json
import math
import struct

import numpy as np

_DTYPES = {
    "bool": "?", "int8": "i1", "int16": "i2", "int32": "i4", "int64": "i8",
    "uint8": "u1", "uint16": "u2", "uint32": "u4", "uint64": "u8",
    "float16": "f2", "float32": "f4", "float64": "f8",
}
_EMPTY = 2**64 - 1


class ZarrError(ValueError):
    """Metadata or data this reader does not support, or that fails a check."""


# ----- CRC32C (Castagnoli), for shard-index checks; numcodecs 0.17 has no crc32c codec -----------
def _crc32c_table() -> list[int]:
    poly, table = 0x82F63B78, []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ poly if c & 1 else c >> 1
        table.append(c)
    return table


_CRC_TABLE = _crc32c_table()


def crc32c(data: bytes) -> int:
    c = 0xFFFFFFFF
    for b in data:
        c = _CRC_TABLE[(c ^ b) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF


# ----- codecs -------------------------------------------------------------------------------------
def _bytes_to_bytes(codec: dict, data: bytes) -> bytes:
    name, conf = codec["name"], codec.get("configuration", {})
    if name == "zstd":
        import numcodecs
        return numcodecs.Zstd().decode(data)
    if name == "gzip":
        import numcodecs
        return numcodecs.GZip().decode(data)
    if name == "blosc":
        import numcodecs
        return numcodecs.Blosc().decode(data)
    if name == "crc32c":
        body, tail = data[:-4], data[-4:]
        if struct.unpack("<I", tail)[0] != crc32c(body):
            raise ZarrError("crc32c check failed")
        return body
    raise ZarrError(f"unsupported codec {name!r} {conf}")


def _split_codecs(codecs: list[dict]) -> tuple[list[dict], dict, list[dict]]:
    """(array->array, array->bytes, bytes->bytes)."""
    aa, ab, bb = [], None, []
    for c in codecs:
        if c["name"] == "transpose":
            if ab is not None:
                raise ZarrError("transpose after the array->bytes codec")
            aa.append(c)
        elif c["name"] in ("bytes", "sharding_indexed"):
            if ab is not None:
                raise ZarrError("two array->bytes codecs")
            ab = c
        else:
            if ab is None:
                raise ZarrError(f"bytes codec {c['name']!r} before the array->bytes codec")
            bb.append(c)
    if ab is None:
        raise ZarrError("no array->bytes codec")
    return aa, ab, bb


def _decode_plain(data: bytes, codecs: list[dict], shape: tuple[int, ...], dtype: str) -> np.ndarray:
    """Decode one non-sharded chunk to an array of `shape` (the chunk shape)."""
    aa, ab, bb = _split_codecs(codecs)
    if ab["name"] != "bytes":
        raise ZarrError("nested sharding is not supported")
    for c in reversed(bb):
        data = _bytes_to_bytes(c, data)
    endian = ab.get("configuration", {}).get("endian", "little")
    dt = np.dtype(_DTYPES[dtype]).newbyteorder("<" if endian == "little" else ">")
    # The bytes codec serialises the array as transposed by the array->array codecs.
    enc_shape = list(shape)
    orders = []
    for c in aa:
        order = c["configuration"]["order"]
        if isinstance(order, str):  # legacy "C"/"F"
            order = list(range(len(shape))) if order == "C" else list(reversed(range(len(shape))))
        orders.append(order)
        enc_shape = [enc_shape[i] for i in order]
    arr = np.frombuffer(data, dtype=dt)
    if arr.size != math.prod(enc_shape):
        raise ZarrError(f"chunk holds {arr.size} values, expected {math.prod(enc_shape)}")
    arr = arr.reshape(enc_shape)
    for order in reversed(orders):
        arr = np.transpose(arr, np.argsort(order))
    return arr.astype(dt.newbyteorder("="), copy=False)


# ----- arrays -------------------------------------------------------------------------------------
# Refuse to fetch a chunk bigger than this (uncompressed): a point read must never pull a
# global grid. Callers can lower it; S13 records the real chunk shapes.
MAX_UNIT_BYTES = 128 * 1024 * 1024   # the real 0.05° chunks are 104 MB (one lead x the globe)


class Array:
    def __init__(self, url: str, meta: dict, getter, max_unit_bytes: int | None = None):
        if meta.get("zarr_format") != 3 or meta.get("node_type") != "array":
            raise ZarrError(f"{url}: not a Zarr v3 array")
        self.url, self.meta, self.get = url.rstrip("/"), meta, getter
        self.shape = tuple(meta["shape"])
        self.dtype = meta["data_type"]
        if self.dtype not in _DTYPES:
            raise ZarrError(f"{url}: unsupported data type {self.dtype!r}")
        grid = meta["chunk_grid"]
        if grid["name"] != "regular":
            raise ZarrError(f"{url}: unsupported chunk grid {grid['name']!r}")
        self.outer = tuple(grid["configuration"]["chunk_shape"])
        enc = meta.get("chunk_key_encoding", {"name": "default"})
        self.key_kind = enc["name"]
        self.sep = enc.get("configuration", {}).get("separator", "/" if self.key_kind == "default" else ".")
        if self.key_kind not in ("default", "v2"):
            raise ZarrError(f"{url}: unsupported chunk key encoding {self.key_kind!r}")
        self.codecs = meta["codecs"]
        _, ab, _ = _split_codecs(self.codecs)
        self.sharded = ab["name"] == "sharding_indexed"
        if self.sharded:
            conf = ab["configuration"]
            self.inner = tuple(conf["chunk_shape"])
            self.inner_codecs = conf["codecs"]
            self.index_codecs = conf.get("index_codecs", [{"name": "bytes"}, {"name": "crc32c"}])
            self.index_end = conf.get("index_location", "end") == "end"
            if any(o % i for o, i in zip(self.outer, self.inner)):
                raise ZarrError(f"{url}: shard shape is not a multiple of the inner chunk shape")
            self.per_shard = tuple(o // i for o, i in zip(self.outer, self.inner))
            self._index_cache: dict[tuple, np.ndarray | None] = {}
        self.unit = self.inner if self.sharded else self.outer
        self.unit_bytes = math.prod(self.unit) * np.dtype(_DTYPES[self.dtype]).itemsize
        self.max_unit_bytes = max_unit_bytes or MAX_UNIT_BYTES
        self.fill = self._fill(meta.get("fill_value"))
        self.attrs = meta.get("attributes", {}) or {}
        self.dims = tuple(meta.get("dimension_names") or [f"dim_{i}" for i in range(len(self.shape))])
        self.requests = 0
        self._last: tuple = (None, None)   # the last decoded unit: several places in one global chunk read it once

    def _fill(self, v):
        if isinstance(v, str):
            return {"NaN": np.nan, "Infinity": np.inf, "-Infinity": -np.inf}.get(v, np.nan)
        return 0 if v is None else v

    def _key(self, idx: tuple[int, ...]) -> str:
        if self.key_kind == "default":
            return "c" + "".join(f"{self.sep}{i}" for i in idx) if idx else "c"
        return self.sep.join(str(i) for i in idx) if idx else "0"

    def _fetch(self, key: str, rng: str | None = None) -> bytes | None:
        self.requests += 1
        try:
            return self.get(f"{self.url}/{key}", rng)
        except FileNotFoundError:
            return None

    def _shard_index(self, shard: tuple[int, ...]) -> np.ndarray | None:
        if shard in self._index_cache:
            return self._index_cache[shard]
        n = math.prod(self.per_shard)
        crc = any(c["name"] == "crc32c" for c in self.index_codecs)
        size = n * 16 + (4 if crc else 0)
        rng = f"bytes=-{size}" if self.index_end else f"bytes=0-{size - 1}"
        raw = self._fetch(self._key(shard), rng)
        if raw is None:
            idx = None
        else:
            if len(raw) != size:
                raise ZarrError(f"{self.url}: shard index is {len(raw)} bytes, expected {size}")
            for c in reversed([c for c in self.index_codecs if c["name"] != "bytes"]):
                raw = _bytes_to_bytes(c, raw)
            idx = np.frombuffer(raw, dtype="<u8").reshape(self.per_shard + (2,))
        self._index_cache[shard] = idx
        return idx

    def _unit(self, idx: tuple[int, ...]) -> np.ndarray | None:
        """Decoded chunk (inner chunk when sharded) at unit index `idx`, or None if absent. The last
        unit is kept, so reading several points from one chunk in a row fetches it once."""
        if self._last[0] == idx:
            return self._last[1]
        u = self._unit_fetch(idx)
        self._last = (idx, u)
        return u

    def _unit_fetch(self, idx: tuple[int, ...]) -> np.ndarray | None:
        if self.unit_bytes > self.max_unit_bytes:
            raise ZarrError(f"{self.url}: chunk is {self.unit_bytes / 1e6:.0f} MB uncompressed, over the "
                            f"{self.max_unit_bytes / 1e6:.0f} MB cap for a point read")
        if not self.sharded:
            raw = self._fetch(self._key(idx))
            return None if raw is None else _decode_plain(raw, self.codecs, self.unit, self.dtype)
        shard = tuple(i // p for i, p in zip(idx, self.per_shard))
        index = self._shard_index(shard)
        if index is None:
            return None
        off, nbytes = (int(x) for x in index[tuple(i % p for i, p in zip(idx, self.per_shard))])
        if off == _EMPTY and nbytes == _EMPTY:
            return None
        raw = self._fetch(self._key(shard), f"bytes={off}-{off + nbytes - 1}")
        if raw is None or len(raw) != nbytes:
            raise ZarrError(f"{self.url}: inner chunk read returned the wrong size")
        return _decode_plain(raw, self.inner_codecs, self.unit, self.dtype)

    def read(self, sel: tuple) -> np.ndarray:
        """Values at `sel` (one int or slice per dimension); int dimensions are dropped."""
        if len(sel) != len(self.shape):
            raise ZarrError(f"selection has {len(sel)} dims, array has {len(self.shape)}")
        ranges, keep = [], []
        for s, n in zip(sel, self.shape):
            if isinstance(s, (int, np.integer)):
                i = int(s) + (n if s < 0 else 0)
                if not 0 <= i < n:
                    raise IndexError(f"index {s} out of range for size {n}")
                ranges.append((i, i + 1)); keep.append(False)
            elif isinstance(s, slice):
                if s.step not in (None, 1):
                    raise ZarrError("only step-1 slices")
                a, b, _ = s.indices(n)
                ranges.append((a, max(a, b))); keep.append(True)
            else:
                raise ZarrError(f"unsupported selection {s!r}")
        out_shape = tuple(b - a for a, b in ranges)
        dt = np.dtype(_DTYPES[self.dtype])
        if dt.kind in "iub" and isinstance(self.fill, float) and not math.isfinite(self.fill):
            dt = np.dtype("f8")  # an integer array with a NaN fill reads as float
        out = np.full(out_shape, self.fill, dtype=dt)
        per_dim = [range(a // u, (b - 1) // u + 1) if b > a else range(0)
                   for (a, b), u in zip(ranges, self.unit)]
        for idx in itertools.product(*per_dim):
            chunk = self._unit(idx)
            if chunk is None:
                continue
            src, dst = [], []
            for (a, b), u, i in zip(ranges, self.unit, idx):
                lo, hi = max(a, i * u), min(b, (i + 1) * u)
                src.append(slice(lo - i * u, hi - i * u)); dst.append(slice(lo - a, hi - a))
            out[tuple(dst)] = chunk[tuple(src)]
        return out.reshape(tuple(n for n, k in zip(out_shape, keep) if k))

    def read_all(self) -> np.ndarray:
        return self.read(tuple(slice(None) for _ in self.shape))


class Group:
    """A Zarr v3 group: array metadata from consolidated metadata when present, else per array."""

    def __init__(self, url: str, getter):
        self.url, self.get = url.rstrip("/"), getter
        meta = json.loads(getter(f"{self.url}/zarr.json", None))
        if meta.get("zarr_format") != 3 or meta.get("node_type") != "group":
            raise ZarrError(f"{url}: not a Zarr v3 group")
        self.meta = meta
        cons = (meta.get("consolidated_metadata") or {}).get("metadata") or {}
        self._metas = {k: v for k, v in cons.items() if v.get("node_type") == "array"}
        self.consolidated = bool(cons)
        self._arrays: dict[str, Array] = {}

    def names(self) -> list[str]:
        """Array names, known only from consolidated metadata (a listing needs the bucket API)."""
        return sorted(self._metas)

    def array(self, name: str) -> Array:
        if name not in self._arrays:
            meta = self._metas.get(name)
            if meta is None:
                meta = json.loads(self.get(f"{self.url}/{name}/zarr.json", None))
            self._arrays[name] = Array(f"{self.url}/{name}", meta, self.get)
        return self._arrays[name]
