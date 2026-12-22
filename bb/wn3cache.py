"""Read WeatherNext 3 products from the wn3-cache branch (Product Document section 24, Readers).

Every main-environment run (and later `bb wn3 ...` seat commands) reads WN3 only from here, never
from Google. The branch is fetched shallowly into a remote-tracking ref (no checkout, nothing
written to the working tree), and every file is validated as a numbers-only product before use:
a product has no text fields, so it cannot carry instructions.

    load(repo) -> Cache(status, products)    products[(init_tag, place, kind)] = PointSeries
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from bb import config, wn3, wn3fetch


@dataclass
class Cache:
    status: dict | None = None
    arrivals: dict[int, list[int]] = field(default_factory=dict)
    quota: dict | None = None
    products: dict[tuple[str, str, str], wn3.PointSeries] = field(default_factory=dict)
    refused: list[str] = field(default_factory=list)

    def newest(self, place: str, kind: str) -> wn3.PointSeries | None:
        keys = sorted(k for k in self.products if k[1] == place and k[2] == kind)
        return self.products[keys[-1]] if keys else None

    def status_line(self, now: datetime | None = None) -> str:
        if not self.status:
            return "WN3 missing"
        return wn3fetch.status_line(self.status)


def load(repo: Path | None = None, remote: str = "origin") -> Cache:
    cfg = config.load("wn3")
    files = wn3fetch.read_cache(repo or config.ROOT, cfg["cache"]["branch"], remote)
    out = Cache()
    for name, data in sorted(files.items()):
        try:
            if name == wn3fetch.STATUS:
                out.status = wn3fetch.read_status(data)
                continue
            if name == wn3fetch.ARRIVALS:
                out.arrivals = wn3fetch.read_arrivals(data)
                continue
            if name == wn3fetch.QUOTA:
                v = wn3fetch._read_npz(data)
                out.quota = {"ym": int(v["month_ym"][0]), "billed": int(v["billed_bytes"][0])}
                continue
            m = wn3fetch.DIR_RE.match(name)
            if not m:
                raise ValueError("not a product path")
            tag, place, kind = m.groups()
            s = wn3.decode_product(data, place, cfg)
            if s.init.strftime("%Y%m%dT%HZ") != tag:
                raise ValueError("init does not match its folder")
            probs = wn3.validate(s, cfg)
            if probs:
                raise ValueError(probs[0])
            out.products[(tag, place, kind)] = s
        except (ValueError, KeyError, OSError) as exc:
            out.refused.append(f"{name[:60]}: {str(exc)[:120]}")
    return out
