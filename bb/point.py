"""Hourly model paths at a point: HRRR (time-lagged), RRFS and the REFS members.

Each source publishes one GRIB2 file per forecast hour with a `.idx`; bb reads the idx, picks
the messages for the fields in config, fetches only those byte ranges and decodes the nearest
grid point. Everything stays at the model's native 1-hour step: a series covers exactly the
forecast hours the file set has, and nothing is interpolated. Precipitation comes from the
one-hour `(f-1)-f hour acc` window, passed through `bb.accum` so every source is handled the
same way. Values are SI: K, m/s, fraction, metres of water.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bb import accum, config, grib, net, units


class OverBudget(ValueError):
    pass


@dataclass(frozen=True)
class Run:
    source: str
    init: datetime
    member: int | None = None

    @property
    def label(self) -> str:
        m = f" m{self.member:03d}" if self.member else ""
        return f"{self.source} {self.init:%Y%m%dT%HZ}{m}"


def _cfg() -> dict:
    return config.load("models")["point"]


def url(run: Run, fhour: int, cfg: dict | None = None) -> str:
    src = (cfg or _cfg())["sources"][run.source]
    path = src["path"].format(ymd=run.init.strftime("%Y%m%d"), hh=run.init.strftime("%H"),
                              f2=f"{fhour:02d}", f3=f"{fhour:03d}", mem=run.member or 0)
    return f"{src['bucket']}/{path}"


def max_fhour(source: str, init: datetime, cfg: dict | None = None) -> int:
    src = (cfg or _cfg())["sources"][source]
    cycles = src.get("cycles")
    if cycles and init.strftime("%H") not in cycles:
        return -1
    synoptic = init.hour % 6 == 0
    return int(src["max_fhour"]["synoptic" if synoptic else "other"])


def window_fhours(init: datetime, tz: str, start_local: int, end_local: int, now: datetime,
                  limit: int) -> list[int]:
    """Forecast hours from the coming night's start (or now, if the night has begun) through
    its end, inside the run's length. Empty if the run doesn't reach the night's end."""
    zone = ZoneInfo(tz)
    out = []
    first = max(1, math.ceil((now - init).total_seconds() / 3600))
    started = False
    for f in range(first, limit + 1):
        local = (init + timedelta(hours=f)).astimezone(zone)
        in_night = local.hour >= start_local or local.hour <= end_local
        if not started:
            if not in_night:
                continue
            started = True
        out.append(f)
        if local.hour == end_local:
            return out
    return []


def entries_for(idx: list[grib.IdxEntry], fhour: int, fields: list[str], cfg: dict | None = None):
    """{field: IdxEntry} for one forecast hour; missing fields are left out (and reported)."""
    spec = (cfg or _cfg())["fields"]
    out, missing = {}, []
    for name in fields:
        var, level, kind = spec[name]
        if kind == "hour_acc":
            want = f"{fhour - 1}-{fhour} hour acc fcst"
            hits = [e for e in idx if e.var == var and e.level.startswith(level) and e.forecast == want]
        else:
            want = f"{fhour} hour fcst"
            hits = [e for e in idx if e.var == var and e.level.startswith(level) and e.forecast == want]
        if hits:
            out[name] = hits[0]
        else:
            missing.append(name)
    return out, missing


def plan_runs(source: str, now: datetime, count: int, need_valid: datetime, skip_newest: int = 0,
              exists=None, cfg: dict | None = None, max_back_h: int = 12) -> list[Run]:
    """Newest cycles whose files reach `need_valid` and whose last needed file exists."""
    cfg = cfg or _cfg()
    src = cfg["sources"][source]
    base = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    found: list[datetime] = []
    for back in range(0, max_back_h + 1):
        init = base - timedelta(hours=back)
        mf = max_fhour(source, init, cfg)
        need = math.ceil((need_valid - init).total_seconds() / 3600)
        if mf < 1 or need > mf or init + timedelta(hours=float(src["availability_h"]) * 0.5) > now:
            continue
        probe = Run(source, init, (src.get("members") or [None])[0])
        if exists is not None and not exists(url(probe, need, cfg) + ".idx"):
            continue
        found.append(init)
        if len(found) >= count + skip_newest:
            break
    inits = found[skip_newest:skip_newest + count]
    members = src.get("members") or [None]
    return [Run(source, i, m) for i in inits for m in members]


def idx_exists(u: str, getter=grib.http_get) -> bool:
    try:
        return len(getter(u, "bytes=0-31")) > 0
    except (net.Throttled, net.BudgetSpent):
        raise
    except OSError:
        return False


def pull(runs_fields: list[tuple[Run, list[int], list[str]]], place: dict, getter=grib.http_get,
         workers: int = 8, max_bytes: int | None = None, decode=grib.point_value) -> dict:
    """Fetch every (run, fhours, fields) job. Returns {run.label: series} plus byte counts.
    Checks the byte total from the idx before fetching any message."""
    cfg = _cfg()
    idx_urls = [(r, f, url(r, f, cfg)) for r, fhs, _ in runs_fields for f in fhs]
    def soft(u: str, rng=None) -> bytes:
        # One run's missing hour (HTTP 404 on its .idx, level 3.4 seg 10b) is a gap for that
        # hour, not the end of the command. Throttling and budget still stop the pull.
        try:
            return getter(u, rng)
        except (net.Throttled, net.BudgetSpent):
            raise
        except OSError:  # urllib's HTTPError is an OSError
            return b""
    texts = grib.fetch_text_many([u + ".idx" for _, _, u in idx_urls], workers, soft)
    fields_of = {r: flds for r, _, flds in runs_fields}
    jobs, keys, missing, absent = [], [], {}, []
    for (r, f, u), text in zip(idx_urls, texts):
        if not text:
            absent.append(f"{r.label} f{f:02d}")
            continue
        ents, miss = entries_for(grib.parse_idx(text), f, fields_of[r], cfg)
        if miss:
            missing.setdefault(r.label, set()).update(miss)
        for name, e in ents.items():
            jobs.append((u, e))
            keys.append((r, f, name))
    planned = sum(e.nbytes or 0 for _, e in jobs)
    cap = max_bytes if max_bytes is not None else int(cfg["max_bytes"])
    if planned > cap:
        raise OverBudget(f"bb point would fetch {planned / 1e6:.0f} MB, over the {cap / 1e6:.0f} MB cap")
    msgs = grib.fetch_messages(jobs, workers=workers, getter=getter)
    raw: dict[Run, dict[int, dict]] = {}
    grid_km = {}
    for (r, f, name), msg in zip(keys, msgs):
        pv = decode(msg, place["lat"], place["lon"])
        raw.setdefault(r, {}).setdefault(f, {"valid": pv.valid})[name] = pv.value
        grid_km[r] = round(pv.distance_km, 2)
    out = {}
    for r, by_f in raw.items():
        out[r.label] = {"source": r.source, "init_utc": r.init.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "member": r.member, "native_step_h": 1, "grid_km": grid_km.get(r),
                        "missing_fields": sorted(missing.get(r.label, [])),
                        "rows": to_rows(by_f)}
    return {"series": out, "bytes": sum(len(m) for m in msgs), "planned_bytes": planned,
            "messages": len(msgs), "absent_hours": absent}


def to_rows(by_f: dict[int, dict]) -> list[dict]:
    """Raw GRIB values -> SI rows at native hours; precip via bb.accum (1-hour windows)."""
    windows = [(f - 1, f, units.to_si(v["apcp_kgm2"], "kg m-2", "length"))
               for f, v in by_f.items() if v.get("apcp_kgm2") is not None]
    precip = {int(iv.end_h): iv.amount_m for iv in accum.deaccumulate(windows)} if windows else {}
    rows = []
    for f in sorted(by_f):
        v = by_f[f]
        row = {"fhour": f, "valid_utc": datetime.strptime(v["valid"], "%Y%m%d%H%M").strftime("%Y-%m-%dT%H:%M:%SZ")}
        for k in ("t2m_k", "td2m_k"):
            if k in v:
                row[k] = round(v[k], 2)
        if "u10_ms" in v and "v10_ms" in v:
            row["wind10m_ms"] = round(math.hypot(v["u10_ms"], v["v10_ms"]), 2)
        if "gust_ms" in v:
            row["gust_ms"] = round(v["gust_ms"], 2)
        for k, out in (("tcdc_pct", "cloud_total"), ("lcdc_pct", "cloud_low")):
            if k in v:
                row[out] = round(units.to_si(v[k], "%", "fraction"), 3)
        if f in precip:
            row["precip_1h_m"] = round(precip[f], 6)
        cats = [c for c, k in (("snow", "csnow"), ("freezing rain", "cfrzr"), ("sleet", "cicep"), ("rain", "crain"))
                if v.get(k, 0) >= 0.5]
        if any(k in v for k in ("csnow", "cfrzr", "cicep", "crain")):
            row["ptype"] = cats
        rows.append(row)
    return rows
