"""List public S3 buckets (NOAA Open Data) without credentials, and derive native time steps.

ListObjectsV2 over plain HTTPS: `?list-type=2&prefix=...`, 1000 keys a page, continued with
the returned token. Each key comes with its LastModified time, which S6 uses as the moment a
file became available.
"""

from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime

from bb import grib

NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


@dataclass(frozen=True)
class S3Object:
    key: str
    size: int
    last_modified: datetime  # UTC


def list_objects(bucket_url: str, prefix: str, getter=grib.http_get, max_pages: int = 20) -> list[S3Object]:
    out: list[S3Object] = []
    token = None
    for _ in range(max_pages):
        q = {"list-type": "2", "prefix": prefix}
        if token:
            q["continuation-token"] = token
        root = ET.fromstring(getter(f"{bucket_url}/?{urllib.parse.urlencode(q)}", None))
        for c in root.iter(f"{NS}Contents"):
            out.append(S3Object(
                key=c.findtext(f"{NS}Key"),
                size=int(c.findtext(f"{NS}Size")),
                last_modified=datetime.fromisoformat(c.findtext(f"{NS}LastModified").replace("Z", "+00:00")),
            ))
        if root.findtext(f"{NS}IsTruncated") != "true":
            return out
        token = root.findtext(f"{NS}NextContinuationToken")
    raise RuntimeError(f"listing {prefix} exceeded {max_pages} pages")


def forecast_hours(keys: list[str], pattern: str) -> list[int]:
    """Forecast hours from keys matching `pattern` (a regex with one group: the hour)."""
    rx = re.compile(pattern)
    return sorted({int(m.group(1)) for k in keys if (m := rx.search(k))})


def step_runs(hours: list[int]) -> list[dict]:
    """Collapse sorted forecast hours into runs of equal step: [{step_h, from_h, to_h}]."""
    if not hours:
        return []
    if len(hours) == 1:
        return [{"step_h": 0, "from_h": hours[0], "to_h": hours[0]}]
    runs: list[dict] = []
    start, step = hours[0], hours[1] - hours[0]
    for a, b in zip(hours, hours[1:]):
        if b - a != step:
            runs.append({"step_h": step, "from_h": start, "to_h": a})
            start, step = a, b - a
    runs.append({"step_h": step, "from_h": start, "to_h": hours[-1]})
    return runs
