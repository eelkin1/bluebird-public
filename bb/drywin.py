"""Dry windows: runs of whole native 6-hour buckets in which members stay dry (level 4.4a seg 7).

Product Document section 10 / overfitting addendum Y-d ("the dry-window finder"). Members carry
joint odds, so the chance a whole run stays dry is the share of members whose total over the run
is below the wet line; NBM's bucket odds are shown beside it as a floor on the chance of rain
(its wettest bucket). Native buckets only: a run never starts or ends inside a bucket.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone


def any_rain(by_bucket: dict[str, dict[str, float]], fs: list[int], wet_m: float) -> tuple[int, int]:
    """(members wet over the buckets fs, members with every bucket)."""
    mems = set.intersection(*(set(by_bucket[str(f)]) for f in fs)) if fs else set()
    wet = sum(1 for m in mems if sum(by_bucket[str(f)][m] for f in fs) >= wet_m)
    return wet, len(mems)


def find(by_bucket: dict[str, dict[str, float]], init: datetime, need_h: float, wet_m: float,
         step_h: int = 6, show: int = 3, nbm: list[dict] | None = None) -> list[dict]:
    """Best dry runs of ceil(need_h / step_h) consecutive buckets, most likely dry first."""
    fs = sorted(int(f) for f in by_bucket)
    k = max(1, math.ceil(need_h / step_h))
    runs = []
    for i in range(len(fs) - k + 1):
        run = fs[i:i + k]
        if run[-1] - run[0] != (k - 1) * step_h:
            continue                                   # a hole in the buckets: not consecutive
        wet, n = any_rain(by_bucket, run, wet_m)
        if not n:
            continue
        a, b = init + timedelta(hours=run[0] - step_h), init + timedelta(hours=run[-1])
        row = {"start_utc": f"{a:%Y-%m-%dT%H:%M:%SZ}", "end_utc": f"{b:%Y-%m-%dT%H:%M:%SZ}",
               "p_dry": round((n - wet) / n, 4), "members_dry": n - wet, "members": n}
        if nbm:
            inside = [x["pop"] for x in nbm if x["start_utc"] >= row["start_utc"] and x["end_utc"] <= row["end_utc"]]
            row["nbm_rain_floor"] = max(inside) if inside else None
        runs.append(row)
    runs.sort(key=lambda r: (-r["p_dry"], r["start_utc"]))
    return runs[:show]
