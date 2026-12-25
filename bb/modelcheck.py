"""    python -m bb.modelcheck run [--at UTC] [--root DIR] [--only hrrr,gfs]
    python -m bb.modelcheck show [--root DIR]

Code only. Nothing pushes, and nothing here feeds the K-ville number or any headline chance: the summaries are
references (the data status card, a by-model line, the desk's seats). Every value is SI and at the model's
native time step: a 3-hourly ensemble's day is made of whole 3-hour blocks, never hours spread inside one.
Sources: NOAA's own files (HRRR, GFS: bb.noaadays, with Open-Meteo behind them), Open-Meteo (ECMWF ENS, GEPS; one call per model for all places, stamped with the run
Open-Meteo says it serves, read before and after), IEM BUFKIT station files (RRFS) and the NOAA analysis
files (RTMA, URMA). A source that fails is a gap; the check always finishes.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import config  # noqa: E402

UTC = timezone.utc
VARS = ["temperature_2m", "precipitation", "snowfall", "wind_gusts_10m", "cloud_cover"]
RANKS = 10                   # a model's futures kept as this many real members, evenly spaced from lowest to highest


def settings() -> dict:
    return config.load("modelcheck")


def _utc(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _get(url: str, rng: str | None = None) -> bytes:
    from bb import omline
    return omline.get(url, rng)


# ----- what Bluebird already has ------------------------------------------------------------------------------

def records(root: Path, model: str, cfg: dict | None = None) -> list[dict]:
    """Every line for `model`, oldest first (files are per UTC day of the pull)."""
    d = root / (cfg or settings())["out_dir"] / model
    out = []
    for p in sorted(d.glob("*.jsonl")) if d.is_dir() else []:
        for line in p.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return sorted(out, key=lambda r: (r.get("run_utc") or "", r.get("pulled_utc") or ""))


def latest(root: Path, model: str, cfg: dict | None = None) -> dict | None:
    recs = records(root, model, cfg)
    return recs[-1] if recs else None


def have(root: Path | None = None) -> dict[str, dict]:
    """{model: {run_utc, pulled_utc}} for every model in config: what bb.datastatus shows as `have_utc`."""
    cfg = settings()
    out = {}
    for m in cfg["models"]:
        rec = latest(root or config.ROOT, m, cfg)
        if rec:
            out[m] = {"run_utc": rec["run_utc"], "pulled_utc": rec.get("pulled_utc")}
    return out


# ----- native steps and days ------------------------------------------------------------------------------------

def native_ok(init: datetime, valid: datetime, native: list) -> bool:
    """True when `valid` is one of the model's own output times (no interpolated hours)."""
    lead = (valid - init).total_seconds() / 3600.0
    if lead < 0:
        return False
    start = 0.0
    for step, to_h in native:
        if lead <= to_h + 1e-9:
            return abs(((lead - start) / step) - round((lead - start) / step)) < 1e-9
        start = float(to_h)
    return False


def _step_at(init: datetime, valid: datetime, native: list) -> int:
    lead = (valid - init).total_seconds() / 3600.0
    for step, to_h in native:
        if lead <= to_h + 1e-9:
            return int(step)
    return int(native[-1][0])


def _day_of_block(valid: datetime, step_h: int, tz: ZoneInfo) -> str:
    """A precipitation block ending at `valid` belongs to the local day holding its middle."""
    mid = valid - timedelta(hours=step_h / 2.0)
    return mid.astimezone(tz).date().isoformat()


def _pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _series(hourly: dict, key: str, member: str = "") -> list:
    return hourly.get(f"{key}{member}") or []


def blocks(times: list[datetime], hourly: dict, init: datetime, native: list, member: str = "") -> list[dict]:
    """Native output times with the instant temperature/gust there and the precipitation and snow of the block
    ending there (Open-Meteo spreads a block's total over its hours; the block sum is the model's own total)."""
    t2m, pr, sn, gu, cl = (_series(hourly, k, member) for k in VARS)
    idx = {t: i for i, t in enumerate(times)}
    out = []
    for i, t in enumerate(times):
        if not native_ok(init, t, native):
            continue
        step = _step_at(init, t, native)
        hrs = [idx.get(t - timedelta(hours=h)) for h in range(step)]
        if any(j is None for j in hrs) or (t - timedelta(hours=step)) < init:
            p = s = None                 # the block isn't all inside the run: no total
        else:
            pv = [pr[j] if j < len(pr) else None for j in hrs]
            sv = [sn[j] if j < len(sn) else None for j in hrs]
            p = None if any(v is None for v in pv) else sum(pv) / 1000.0           # mm -> m
            s = None if any(v is None for v in sv) else sum(sv) / 100.0 * 10.0 / 7.0   # 7:1 cm -> 10:1 m (as the desk's)
        tv = t2m[i] if i < len(t2m) else None
        gv = gu[i] if i < len(gu) else None
        out.append({"t": t, "step": step, "t_k": None if tv is None else tv + 273.15,
                    "gust_ms": None if gv is None else gv / 3.6, "precip_m": p, "snow_m": s,
                    "cloud_pct": cl[i] if i < len(cl) else None})
    return out


def split_snow(times: list[datetime], hourly: dict, init: datetime, native: list) -> dict:
    """`hourly` with a `snowfall` series (cm at 7:1, as Open-Meteo gives the others') for a model that forecasts none: all of a
    block's water is snow when the 2 m temperature at the block's end is at or below snowfamilies.SPLIT_T_C, else none of it."""
    from bb.snowfamilies import SPLIT_T_C
    out = dict(hourly)
    idx = {t: i for i, t in enumerate(times)}
    for m in members_in(hourly):
        t2m, pr = _series(hourly, "temperature_2m", m), _series(hourly, "precipitation", m)
        sn: list = [None] * len(times)
        for t, i in idx.items():
            if not native_ok(init, t, native) or i >= len(t2m) or t2m[i] is None:
                continue
            for h in range(_step_at(init, t, native)):
                j = idx.get(t - timedelta(hours=h))
                if j is not None and j < len(pr) and pr[j] is not None:
                    sn[j] = 0.7 * pr[j] if t2m[i] <= SPLIT_T_C else 0.0          # mm of water -> cm at 7:1
        out[f"snowfall{m}"] = sn
    return out


def ranks(xs: list[float], nd: int) -> list[float]:
    """RANKS of the values at even ranks (bb.dots.twenty's rule): each one is a real member's, never a blend of two."""
    s = sorted(xs)
    return [round(s[min(len(s) - 1, int((i + 0.5) / RANKS * len(s)))], nd) for i in range(RANKS)]


def is_snow(precip_m: float, snow_m: float | None) -> bool:
    """At least half of the block's water fell as snow (`snow_m` is depth at 10:1)."""
    return snow_m is not None and snow_m / 10.0 >= precip_m / 2.0


def ens_steps(times, hourly, init, native, wet_m: float) -> list[list]:
    """[[valid_utc, step_h, temperatures K, gusts m/s, mean cloud %, share wet, share snowing], ...] at the model's own
    output times. Wet: `wet_m` or more in the block ending then; the snowing share is part of the wet one, None when the
    snow couldn't be read."""
    per: dict[datetime, list[dict]] = {}
    for m in members_in(hourly):
        for b in blocks(times, hourly, init, native, m):
            per.setdefault(b["t"], []).append(b)
    out = []
    for t in sorted(per):
        bs = per[t]
        tk, gu, cl = ([b[k] for b in bs if b[k] is not None] for k in ("t_k", "gust_ms", "cloud_pct"))
        pr = [b for b in bs if b["precip_m"] is not None]
        if not tk or not pr:                     # the run's first hour has no block behind it yet
            continue
        wet = [b for b in pr if b["precip_m"] >= wet_m]
        out.append([_utc(t), bs[0]["step"], ranks(tk, 1), ranks(gu, 1) if gu else None,
                    round(statistics.fmean(cl)) if cl else None, round(len(wet) / len(pr), 3),
                    None if all(b["snow_m"] is None for b in pr) else
                    round(sum(is_snow(b["precip_m"], b["snow_m"]) for b in wet) / len(pr), 3)])
    return out


def det_hours(times, hourly, init, native) -> list[list]:
    """[[valid_utc, temperature K, gust m/s, cloud %, rain m, snow m], ...] for a single run's own hours."""
    return [[_utc(b["t"]), round(b["t_k"], 1), None if b["gust_ms"] is None else round(b["gust_ms"], 1), b["cloud_pct"],
             round(b["precip_m"], 5), None if b["snow_m"] is None else round(b["snow_m"], 4)]
            for b in blocks(times, hourly, init, native) if b["t_k"] is not None and b["precip_m"] is not None]


def days_of(bl: list[dict], tz: ZoneInfo, ndays: int, first: str) -> dict[str, dict]:
    """Per local day: high/low of the instant temperatures, the block totals and the strongest gust."""
    out: dict[str, dict] = {}
    for b in bl:
        dt = b["t"].astimezone(tz).date().isoformat()
        bd = _day_of_block(b["t"], b["step"], tz)
        for day, key, v in ((dt, "t", b["t_k"]), (dt, "g", b["gust_ms"]), (bd, "p", b["precip_m"]),
                            (bd, "s", b["snow_m"])):
            if v is None:
                continue
            out.setdefault(day, {"t": [], "g": [], "p": [], "s": [], "hours": 0})[key].append(v)
        out.setdefault(bd, {"t": [], "g": [], "p": [], "s": [], "hours": 0})
        if b["precip_m"] is not None:
            out[bd]["hours"] += b["step"]
    last = (datetime.fromisoformat(first) + timedelta(days=ndays - 1)).date().isoformat()
    res = {}
    for day in sorted(out):
        if day < first or day > last:
            continue
        d = out[day]
        res[day] = {"high_k": max(d["t"]) if d["t"] else None, "low_k": min(d["t"]) if d["t"] else None,
                    "precip_m": round(sum(d["p"]), 6) if d["p"] else None,
                    "snow_m": round(sum(d["s"]), 5) if d["s"] else None,
                    "gust_ms": round(max(d["g"]), 2) if d["g"] else None, "hours": d["hours"],
                    "partial": d["hours"] < 24}
    return res


def det_summary(times, hourly, init, native, tz, ndays, first) -> list[dict]:
    out = []
    for day, d in days_of(blocks(times, hourly, init, native), tz, ndays, first).items():
        out.append({"date": day, **{k: (round(v, 2) if isinstance(v, float) and k.endswith("_k") else v)
                                    for k, v in d.items()}})
    return out


def members_in(hourly: dict) -> list[str]:
    """'' (control) plus '_member01'... as Open-Meteo names them."""
    ms = sorted({k[len("temperature_2m"):] for k in hourly if k.startswith("temperature_2m")})
    return ms


def ens_summary(times, hourly, init, native, tz, ndays, first, th: dict) -> list[dict]:
    per: dict[str, list[dict]] = {}
    for m in members_in(hourly):
        for day, d in days_of(blocks(times, hourly, init, native, m), tz, ndays, first).items():
            per.setdefault(day, []).append(d)
    out = []
    for day in sorted(per):
        ds = per[day]
        hi = [d["high_k"] for d in ds if d["high_k"] is not None]
        lo = [d["low_k"] for d in ds if d["low_k"] is not None]
        pr = [d["precip_m"] for d in ds if d["precip_m"] is not None]
        sn = [d["snow_m"] for d in ds if d["snow_m"] is not None]
        gu = [d["gust_ms"] for d in ds if d["gust_ms"] is not None]
        row = {"date": day, "members": len(ds), "partial": any(d["partial"] for d in ds)}
        for name, xs in (("high_k", hi), ("low_k", lo)):
            if xs:
                row[name] = {"p10": round(_pct(xs, 0.1), 2), "p50": round(statistics.median(xs), 2),
                             "p90": round(_pct(xs, 0.9), 2)}
        if pr:
            row["precip_m_p50"] = round(statistics.median(pr), 6)
            row["p_rain"] = round(sum(x >= th["rain_m"] for x in pr) / len(pr), 3)
        if sn:
            row["p_snow"] = round(sum(x >= th["snow_m"] for x in sn) / len(sn), 3)
        if gu:
            row["p_gust"] = round(sum(x >= th["gust_ms"] for x in gu) / len(gu), 3)
        row["fan"] = {k: ranks(xs, nd) for k, xs, nd in (("high_k", hi, 1), ("low_k", lo, 1), ("precip_m", pr, 5),
                                                         ("snow_m", sn, 4), ("gust_ms", gu, 1)) if xs}
        out.append(row)
    return out


# ----- sources ----------------------------------------------------------------------------------------------------

def om_meta(url: str, get) -> datetime | None:
    try:
        j = json.loads(get(url).decode())
        return datetime.fromtimestamp(int(j["last_run_initialisation_time"]), UTC)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def om_available(url: str, get) -> datetime | None:
    """When Open-Meteo says the newest run became available (its metadata's last_run_availability_time)"""
    try:
        j = json.loads(get(url).decode())
        return datetime.fromtimestamp(int(j["last_run_availability_time"]), UTC)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def om_url(spec: dict, places: list[dict], init: datetime, now: datetime) -> str:
    reach_h = max(t for _, t in spec["native"])
    end = init + timedelta(hours=reach_h)
    days = max(1, min(16, (end.date() - now.date()).days + 1))
    q = {"latitude": ",".join(f"{p['lat']:.4f}" for p in places),
         "longitude": ",".join(f"{p['lon']:.4f}" for p in places),
         "models": spec["om_model"], "hourly": ",".join(spec.get("vars") or VARS), "timezone": "UTC",
         "past_days": 1, "forecast_days": days}
    return f"{spec['url']}?{urlencode(q)}"


def _om_blocks(j) -> list[dict]:
    return j if isinstance(j, list) else [j]


def valley_snow(spec: dict, blk: dict, places: list[dict], init: datetime, now: datetime, get) -> dict:
    """One place's hours, its snow counted the way the desk counts it (bb.valleysnow). No snow at all when that can't be read:
    the model's row then has no snow share, where Open-Meteo's own would differ from the trip card's."""
    from bb import snowfamilies, valleysnow
    h = blk.get("hourly") or {}
    fam = next((k for k, f in snowfamilies.FAMILIES.items() if f["model"] == spec["om_model"]), "")
    try:
        q = dict(parse_qsl(urlsplit(om_url(spec, places, init, now)).query))
        return valleysnow.recut(fam, blk, q, get, init=init)[0]
    except (OSError, ValueError, KeyError) as x:
        print(f"modelcheck: valley snow for {spec['om_model']}: {type(x).__name__}: {x}"[:200])
        return {k: v for k, v in h.items() if not k.startswith("snowfall")}


def pull_open_meteo(spec: dict, places: list[dict], now: datetime, get, cfg: dict, ens: bool) -> dict:
    before = om_meta(spec["meta_url"], get)
    if before is None:
        return {"gap": "run metadata unreadable"}
    body = json.loads(get(om_url(spec, places, before, now)).decode())
    snow = [valley_snow(spec, b, places, before, now, get) if ens and not b.get("error") and spec.get("snow") != "split" else None
            for b in _om_blocks(body)]              # any second pull, inside the same check that the run didn't change
    after = om_meta(spec["meta_url"], get)
    if after != before:
        return {"gap": f"run changed during the pull ({_utc(before)} -> {after and _utc(after)})"}
    avail = om_available(spec["meta_url"], get)
    out = []
    for p, blk, with_snow in zip(places, _om_blocks(body), snow):
        if blk.get("error"):
            out.append({"id": p["id"], "gap": str(blk.get("reason"))[:120]})
            continue
        h = blk.get("hourly") or {}
        times = [datetime.fromisoformat(t).replace(tzinfo=UTC) for t in h.get("time", [])]
        if spec.get("snow") == "split":
            h = split_snow(times, h, before, spec["native"])
        elif ens:
            h = with_snow
        tz = ZoneInfo(p.get("tz") or cfg.get("tz", "America/New_York"))
        first = now.astimezone(tz).date().isoformat()
        args = (times, h, before, spec["native"], tz, int(cfg["summary_days"]), first)
        days = ens_summary(*args, cfg["thresholds"]) if ens else det_summary(*args)
        row = {"id": p["id"], "days": days}
        if ens and not any(k.startswith("snowfall") for k in h) and any(k.startswith("snowfall") for k in blk.get("hourly") or {}):
            row["snow_gap"] = True              # `lacks` asks for this run again next hour
        if ens:
            row["steps"] = ens_steps(times, h, before, spec["native"], float(cfg["thresholds"]["rain_m"]))
        elif spec.get("hourly_from_h"):
            hrs = det_hours(times, h, before, spec["native"])
            if hrs and _parse(hrs[-1][0]) - before >= timedelta(hours=float(spec["hourly_from_h"])):
                row["hourly"] = hrs
        out.append(row)
    return {"run": before, "places": out, "available": avail}


def newest_long_hrrr(spec: dict, now: datetime, get) -> datetime | None:
    """The newest HRRR run whose last hour is on NOAA's bucket: the whole run is there."""
    from bb import point
    base = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    for back in range(1, int(spec["back_h"]) + 1):
        init = base - timedelta(hours=back)
        if f"{init:%H}" in spec["cycles"] and point.idx_exists(point.url(point.Run("hrrr", init), int(spec["to_h"])) + ".idx", get):
            return init
    return None


def pull_noaa_hours(spec: dict, places: list[dict], now: datetime, get, decode=None) -> dict:
    """HRRR's own hours from now to the end of its newest long run, read from NOAA's files: `hourly` rows as `det_hours`
    writes them. A run with an hour or a field missing is a gap, never a line with a hole in it."""
    from bb import grib, point, watch
    decode = decode or grib.point_value
    run = newest_long_hrrr(spec, now, get)
    if run is None:
        return {"gap": "no whole HRRR run on NOAA's bucket"}
    inside = [p for p in places if watch._in_box(p["lat"], p["lon"])]
    out = [{"id": p["id"], "gap": "outside HRRR's map"} for p in places if p not in inside]
    if not inside:
        return {"run": run, "places": out}
    fhs = range(max(1, int((now - run).total_seconds() // 3600)), int(spec["to_h"]) + 1)
    urls = [point.url(point.Run("hrrr", run), f) for f in fhs]
    jobs, keys = [], []
    for f, u, text in zip(fhs, urls, grib.fetch_text_many([u + ".idx" for u in urls], getter=get)):
        found, missing = point.entries_for(grib.parse_idx(text), f, list(spec["fields"]), spec)
        if missing:
            return {"gap": f"hour {f} has no {', '.join(missing)}"}
        for name, e in found.items():
            jobs.append((u, e))
            keys.append((f, name))
    msgs = grib.fetch_messages(jobs, getter=get)
    for p in inside:
        v: dict[int, dict] = {}
        for (f, name), m in zip(keys, msgs):
            v.setdefault(f, {})[name] = decode(m, p["lat"], p["lon"]).value
        out.append({"id": p["id"], "hourly": [
            [_utc(run + timedelta(hours=f)), round(x["t_k"], 1), round(x["gust_ms"], 1), round(x["cloud_pct"]), round(x["water_mm"] / 1000, 5),
             round(x["snow_water_mm"] / 1000 * float(spec["snow_ratio"]), 4)] for f, x in sorted(v.items())]})
    return {"run": run, "places": out}


def pull_noaa_days(spec: dict, places: list[dict], now: datetime, get, cfg: dict) -> dict:
    """HRRR's and GFS's days from NOAA's files"""
    from bb import noaadays
    try:
        got = noaadays.pull(spec, places, now, get, cfg)
    except Exception as e:  # noqa: BLE001 - the other source is asked next
        got = {"gap": f"{type(e).__name__}: {e}"[:120]}
    if "gap" not in got:
        return got
    try:
        other = pull_open_meteo(spec, places, now, get, cfg, ens=False)
    except Exception as e:  # noqa: BLE001
        other = {"gap": f"{type(e).__name__}: {e}"[:120]}
    if "gap" in other:
        return {"gap": f"NOAA: {got['gap']}; Open-Meteo: {other['gap']}"}
    return other | {"via": "open_meteo"}


def newest_bufkit(model: str, now: datetime, get, station: str) -> tuple[datetime, dict]:
    from bb import sounding
    return sounding.fetch(model, now, getter=lambda u, r=None: get(u, r), station=station)


def pull_bufkit(spec: dict, places: list[dict], now: datetime, get, cfg: dict) -> dict:
    from bb import sounding
    st = [p for p in places if p["id"] in sounding.stations()]
    if not st:
        return {"gap": "no place here has a BUFKIT station file"}
    run, out = None, []
    for p in st:
        try:
            cyc, d = newest_bufkit(spec["model"], now, get, p["id"])
        except (OSError, LookupError, ValueError) as e:
            out.append({"id": p["id"], "gap": f"{type(e).__name__}: {e}"[:120]})
            continue
        run = cyc if run is None else max(run, cyc)
        tz = ZoneInfo(p.get("tz") or cfg.get("tz", "America/New_York"))
        first = now.astimezone(tz).date().isoformat()
        rows = d["surface"]
        times = [r["valid_utc"] for r in rows]
        hourly = {"temperature_2m": [None if r.get("t2m_k") is None else r["t2m_k"] - 273.15 for r in rows],
                  "precipitation": [r.get("P01M") for r in rows], "snowfall": [], "wind_gusts_10m": []}
        out.append({"id": p["id"], "run_utc": _utc(cyc),
                    "days": det_summary(times, hourly, cyc, [[1, 84]], tz, int(cfg["summary_days"]), first)})
    return {"run": run, "places": out} if run else {"gap": "; ".join(x.get("gap", "") for x in out)[:200]}


def newest_analysis(kind: str, now: datetime, back_h: int, place: dict, get) -> dict | None:
    from bb import analysis
    base = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    for h in range(int(back_h) + 1):
        valid = base - timedelta(hours=h)
        try:
            a = analysis.point(kind, valid, place["lat"], place["lon"], getter=lambda u, r=None: get(u, r))
        except (OSError, LookupError, ValueError):
            continue
        return a | {"valid": valid}
    return None


def pull_analysis(spec: dict, places: list[dict], now: datetime, get, cfg: dict, have: datetime | None) -> dict:
    """The newest analysed hour; stops early when it is the hour Bluebird already has."""
    first = newest_analysis(spec["kind"], now, int(spec["back_h"]), places[0], get)
    if first is None:
        return {"gap": f"no {spec['kind']} analysis in the last {spec['back_h']} h"}
    run = first["valid"]
    if have is not None and run <= have:
        return {"run": run, "places": None}
    out = []
    for i, p in enumerate(places):
        a = first if i == 0 else newest_analysis(spec["kind"], run + timedelta(minutes=59), 0, p, get)
        if a is None:
            out.append({"id": p["id"], "gap": "analysis point unreadable"})
            continue
        out.append({"id": p["id"], "values": {k: (round(v, 2) if isinstance(v, float) else v)
                                              for k, v in a.items() if k not in ("valid", "kind", "valid_utc")}})
    return {"run": run, "places": out}


def newest_run(model: str, spec: dict, now: datetime, get, places: list[dict]) -> datetime | None:
    """The newest run that is out, read cheaply (no data): Open-Meteo's metadata; BUFKIT/analysis read inside."""
    if spec["via"] in ("open_meteo", "open_meteo_ens"):
        return om_meta(spec["meta_url"], get)
    if spec["via"] == "noaa_hours":
        return newest_long_hrrr(spec, now, get)
    if spec["via"] == "noaa_days":
        from bb import noaadays
        try:
            run = noaadays.newest(spec, now, get)
        except OSError:
            run = None
        return run or om_meta(spec["meta_url"], get)
    return None


# ----- the check ------------------------------------------------------------------------------------------------------

def _parse(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def lacks(prev: dict | None, spec: dict, places: list[dict]) -> bool:
    """"""
    if not prev or not str(spec["via"]).startswith(("open_meteo", "noaa_")):
        return False
    got = {p["id"]: p for p in prev.get("places") or []}
    return any(p["id"] not in got or got[p["id"]].get("snow_gap") or (spec["via"] == "open_meteo_ens" and "steps" not in got[p["id"]] and "gap" not in got[p["id"]])
               for p in places)


def check(now: datetime, root: Path | None = None, get=None, places: list[dict] | None = None,
          only: list[str] | None = None, write: bool = True, out_root: Path | None = None) -> dict:
    """One pass over every model. Returns {model: {status new | have | gap | late, run_utc, seconds, ...}}."""
    root = root or config.ROOT
    cfg = settings()
    own_line = get is None
    get = get or _get
    own: list[dict] = []
    if places is None:
        from bb import planpage, watch
        places = watch.places(now, root)[0]
        try:
            own = planpage.own_places(now, root, places)      # a plan's own spot, for its page (Open-Meteo models only)
        except Exception:  # noqa: BLE001 - the screened places come first
            own = []
    screened = [p for p in places if p.get("lat") is not None]
    out_root = out_root or root          # where the records live (a practice run writes elsewhere)
    t0 = time.monotonic()
    res: dict[str, dict] = {}
    shared = get
    for model, spec in cfg["models"].items():
        if only and model not in only:
            continue
        get = shared
        if own_line and spec.get("own_line"):          # shown, never counted: its refusals stay off the ensembles' line
            from bb import snowfamilies
            get = snowfamilies.beside_get()
        if time.monotonic() - t0 > float(cfg["time_budget_s"]):
            res[model] = {"status": "late", "detail": "time budget spent; next hour"}
            continue
        places = screened + (own if spec["via"].startswith(("open_meteo", "noaa_days")) else [])
        if not places:
            res[model] = {"status": "gap", "detail": "no US place to pull for"}
            continue
        t = time.monotonic()
        prev = latest(out_root, model, cfg)
        have = _parse(prev.get("run_utc")) if prev else None
        again = lacks(prev, spec, places)
        try:
            newest = newest_run(model, spec, now, get, places)
            if newest is not None and have is not None and newest <= have and not (again and newest == have):
                res[model] = {"status": "have", "run_utc": _utc(have), "seconds": round(time.monotonic() - t, 1)}
                continue
            if spec["via"] == "open_meteo":
                got = pull_open_meteo(spec, places, now, get, cfg, ens=False)
            elif spec["via"] == "open_meteo_ens":
                got = pull_open_meteo(spec, places, now, get, cfg, ens=True)
            elif spec["via"] == "noaa_days":
                got = pull_noaa_days(spec, places, now, get, cfg)
            elif spec["via"] == "noaa_hours":
                got = pull_noaa_hours(spec, places, now, get)
            elif spec["via"] == "bufkit":
                got = pull_bufkit(spec, places, now, get, cfg)
            else:
                got = pull_analysis(spec, places, now, get, cfg, have)
        except Exception as e:  # noqa: BLE001 - one model must not stop the check
            got = {"gap": f"{type(e).__name__}: {e}"[:200]}
        secs = round(time.monotonic() - t, 1)
        if "gap" in got:
            res[model] = {"status": "gap", "detail": got["gap"], "seconds": secs,
                          "run_utc": _utc(have) if have else None}
            continue
        run = got["run"]
        if (have is not None and run <= have and not (again and run == have)) or got["places"] is None:
            res[model] = {"status": "have", "run_utc": _utc(max(run, have) if have else run), "seconds": secs}
            continue
        line = {"schema": "modelcheck.v1", "model": model, "run_utc": _utc(run), "pulled_utc": _utc(now),
                "via": got.get("via", spec["via"]), "places": got["places"]}
        if got.get("available"):
            line["available_utc"] = _utc(got["available"])
        if write:
            p = out_root / cfg["out_dir"] / model / f"{now.astimezone(UTC):%Y%m%d}.jsonl"
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a") as f:
                f.write(json.dumps(line, separators=(",", ":")) + "\n")
        res[model] = {"status": "new", "run_utc": _utc(run), "seconds": secs,
                      "path": str((Path(cfg["out_dir"]) / model / f"{now.astimezone(UTC):%Y%m%d}.jsonl"))}
    return res


def lags(root: Path | None = None, days: int = 7, now: datetime | None = None) -> dict:
    """"""
    root = root or config.ROOT
    cfg = settings()
    now = now or datetime.now(UTC)
    out = {}
    for model, spec in cfg["models"].items():
        d = root / cfg["out_dir"] / model
        rows = []
        for p in sorted(d.glob("*.jsonl")) if d.exists() else []:
            for ln in p.read_text().splitlines():
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                run = _parse(r.get("run_utc"))
                seen = _parse(r.get("available_utc")) or _parse(r.get("pulled_utc"))
                if run and seen and now - run <= timedelta(days=days):
                    rows.append((run, (seen - run).total_seconds() / 3600, bool(r.get("available_utc")),
                                 r.get("pulled_utc")))
        if rows:          # the model's very first pass found a run already out for hours: not a sighting
            first = min(x[3] or "" for x in rows)
            rows = [x[:3] for x in rows if x[2] or x[3] != first]
        if not rows:
            continue
        hs = sorted(h for _, h, _ in rows)

        def p90(v: list[float]) -> float:
            v = sorted(v)
            return round(v[min(len(v) - 1, int(round(0.9 * (len(v) - 1))))], 2)
        by = {}
        for run, h, _ in rows:
            by.setdefault(f"{run:%H}", []).append(h)
        exact = all(e for _, _, e in rows)
        out[model] = {"n": len(rows), "p90_h": p90(hs), "max_h": round(hs[-1], 2), "exact": exact,
                      "by_cycle": {k: p90(v) for k, v in sorted(by.items())}, "expect_h": spec.get("expect_h"),
                      "suggest_h": round(p90(hs) + (0.5 if exact else 0.0), 1)}
    return out


def summary_line(res: dict) -> str:
    new = [m for m, r in res.items() if r["status"] == "new"]
    gaps = [m for m, r in res.items() if r["status"] in ("gap", "late")]
    s = f"models: {len(new)} new ({', '.join(new) or 'none'})"
    return s + (f", gaps {', '.join(gaps)}" if gaps else "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb modelcheck")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--at")
    r.add_argument("--root")
    r.add_argument("--only")
    r.add_argument("--out", help="write records under this folder instead of the root (practice runs)")
    s = sub.add_parser("show")
    s.add_argument("--root")
    lg = sub.add_parser("lags", help="posting lags from the records (p90 per model and cycle) against expect_h")
    lg.add_argument("--root")
    lg.add_argument("--days", type=int, default=7)
    a = ap.parse_args(argv)
    root = Path(a.root) if a.root else None
    if a.cmd == "lags":
        print(json.dumps(lags(root, a.days), indent=1))
        return 0
    if a.cmd == "show":
        cfg = settings()
        for m in cfg["models"]:
            rec = latest(root or config.ROOT, m, cfg)
            print(f"{m:6} {rec['run_utc'] if rec else '-'}")
        return 0
    now = datetime.fromisoformat(a.at.replace("Z", "+00:00")) if a.at else datetime.now(UTC)
    res = check(now, root, only=a.only.split(",") if a.only else None, out_root=Path(a.out) if a.out else None)
    print(json.dumps(res, indent=1))
    print(summary_line(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
