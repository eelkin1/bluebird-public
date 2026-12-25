"""NBM period extremes at a point: overnight minimum, daytime maximum, 24-hour peak gust (level 3.3).

This module finds every such window ending within `fhour_max` hours of the newest synoptic cycle
whose last needed file exists, fetches each percentile message once (they are national grids)
and reads the nearest grid point for every place. Values stay SI (K, m/s). The windows are NBM's
own; nothing is interpolated or stretched to fit an asked window (that is `bb.baseline`'s
slack rule).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from bb import config, grib

STATS = {("TMP", "2 m above ground", "min"): "temp_min",
         ("TMP", "2 m above ground", "max"): "temp_max",
         ("GUST", "10 m above ground", "max"): "gust_max"}
WINDOW = re.compile(r"^(\d+)-(\d+) (hour|day) (min|max) fcst$")   # 06/18Z gusts: "0-1 day max fcst"


class NbmWinError(ValueError):
    pass


def _cfg() -> dict:
    return config.load("snapshot")["nbm"]


def qmd_url(cycle: datetime, fhour: int) -> str:
    m = config.load("models")["nbm"]
    return f"{m['bucket']}/" + m["qmd_path"].format(ymd=f"{cycle:%Y%m%d}", hh=f"{cycle:%H}", fff=f"{fhour:03d}")


def cycles(now: datetime, back_h: int = 24) -> list[datetime]:
    """Synoptic cycles (00/06/12/18 UTC) newest first, starting at or before `now`."""
    t = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    t -= timedelta(hours=t.hour % 6)
    return [t - timedelta(hours=6 * k) for k in range(back_h // 6 + 1)]


def windows(cycle: datetime, idx_by_fhour: dict[int, str], percentiles: list[int]) -> list[dict]:
    """Every window statistic in the idx texts: kind, start/end (UTC), fhour, {pct: IdxEntry}."""
    want = {f"{p}% level": p for p in percentiles}
    found: dict[tuple, dict] = {}
    for fh, text in sorted(idx_by_fhour.items()):
        for e in grib.parse_idx(text):
            m = WINDOW.match(e.forecast)
            if not m or e.extra not in want:
                continue
            k = 24 if m.group(3) == "day" else 1
            a, b = int(m.group(1)) * k, int(m.group(2)) * k
            kind = STATS.get((e.var, e.level, m.group(4)))
            if kind is None or b != fh:
                continue
            w = found.setdefault((kind, a, b), {
                "kind": kind, "fhour": fh,
                "start_utc": f"{cycle + timedelta(hours=a):%Y-%m-%dT%H:%M:%SZ}",
                "end_utc": f"{cycle + timedelta(hours=b):%Y-%m-%dT%H:%M:%SZ}", "entries": {}})
            w["entries"].setdefault(want[e.extra], e)      # a repeated field: keep the first
    out = []
    for w in found.values():
        if len(w["entries"]) == len(percentiles):
            out.append(w)
    return sorted(out, key=lambda w: (w["end_utc"], w["kind"]))


def pull(places: list[dict], now: datetime, getter=grib.http_get, cfg: dict | None = None) -> dict:
    """{"cycle_utc", "by_place": {id: [{kind, start_utc, end_utc, product, pcts}]}, "gaps"}.

    Never raises for missing data: a cycle without its last file falls back one cycle, and a
    failed fetch is a gap."""
    cfg = cfg or _cfg()
    pcts = [int(p) for p in cfg["percentiles"]]
    fhours = list(range(int(cfg["fhour_step"]), int(cfg["fhour_max"]) + 1, int(cfg["fhour_step"])))
    gaps: list[str] = []
    for cyc in cycles(now - timedelta(seconds=float(cfg["latency_s"]))):
        try:
            texts = grib.fetch_text_many([qmd_url(cyc, f) + ".idx" for f in fhours], workers=4, getter=getter)
        except Exception as e:  # noqa: BLE001 - this cycle is incomplete: try the one before
            gaps.append(f"nbm {cyc:%Y%m%d%H}: {type(e).__name__}"[:100])
            continue
        wins = windows(cyc, dict(zip(fhours, texts)), pcts)
        wins = [w for w in wins if w["kind"] in cfg.get("kinds", STATS.values())]
        if not wins:
            gaps.append(f"nbm {cyc:%Y%m%d%H}: no window statistics")
            continue
        jobs = [(qmd_url(cyc, w["fhour"]), w["entries"][p]) for w in wins for p in pcts]
        try:
            msgs = grib.fetch_messages(jobs, workers=8, getter=getter)
        except Exception as e:  # noqa: BLE001
            return {"cycle_utc": f"{cyc:%Y-%m-%dT%H:%M:%SZ}", "by_place": {},
                    "gaps": gaps + [f"nbm messages: {type(e).__name__}: {e}"[:140]]}
        by_place: dict[str, list[dict]] = {}
        for p in places:
            rows, i = [], 0
            for w in wins:
                vals = {}
                for pc in pcts:
                    vals[str(pc)] = round(grib.point_value(msgs[i], p["lat"], p["lon"]).value, 2)
                    i += 1
                rows.append({"kind": w["kind"], "start_utc": w["start_utc"], "end_utc": w["end_utc"],
                             "cycle_utc": f"{cyc:%Y-%m-%dT%H:%M:%SZ}",
                             "product": f"NBM qmd {cyc:%Y%m%d %H}Z {w['kind']}", "pcts": vals})
            by_place[p["id"]] = rows
        # cycles skipped on the way are normal (files land late): notes, not gaps
        return {"cycle_utc": f"{cyc:%Y-%m-%dT%H:%M:%SZ}", "by_place": by_place, "gaps": [], "skipped": gaps}
    return {"cycle_utc": None, "by_place": {}, "gaps": gaps + ["nbm: no cycle answered"]}
