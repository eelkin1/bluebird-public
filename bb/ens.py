"""Global ensemble members at a point: GEFS, ECMWF ENS and GEPS, at their native 3-hour step."""

from __future__ import annotations

import json
import math
import os
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import numpy as np

from bb import config, grib, net, units


class OverBudget(ValueError):
    pass


def _cfg() -> dict:
    return config.load("models")["ens"]


def _src(name: str, cfg: dict | None = None) -> dict:
    return (cfg or _cfg())["sources"][name]


def utc_text(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def url(source: str, init: datetime, fhour: int, member: str | None = None, cfg: dict | None = None,
        base: str | None = None) -> str:
    s = _src(source, cfg)
    tmpl = s["path"]
    old = s.get("path_before")
    if old and init < datetime.strptime(old["before_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc):
        tmpl = old["path"]
    path = tmpl.format(ymd=init.strftime("%Y%m%d"), hh=init.strftime("%H"), f=fhour,
                            f3=f"{fhour:03d}", mem=member or "")
    return f"{base or s['bucket']}/{path}"


def mirror_bases(source: str, init: datetime, now: datetime | None = None, cfg: dict | None = None) -> list[str]:
    """Bases to try, in order, for one run. A mirror with `keep_h` is skipped once the run is
    older than that (data.ecmwf.int keeps ~4 days). Without `mirrors`: just the bucket."""
    s = _src(source, cfg)
    ms = s.get("mirrors")
    if not ms:
        return [s["bucket"]]
    now = now or datetime.now(timezone.utc)
    in_run = os.environ.get("BLUEBIRD_RUN_ID", "").startswith("r")   # bb.net refuses build-only hosts there
    ms = [m for m in ms if not (in_run and m.get("build_only"))]
    out = [m["base"] for m in ms
           if m.get("keep_h") is None or now - init <= timedelta(hours=float(m["keep_h"]))]
    return out or [ms[-1]["base"]]


def _fallback_ok(exc: BaseException) -> bool:
    """Try the next mirror on a throttle, a server error, a missing file or a network error;
    never on the run's call budget (that is spent whichever mirror answers)."""
    if isinstance(exc, net.BudgetSpent):
        return False
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code in (404, 429) or code >= 500
    return isinstance(exc, OSError)


def with_mirrors(getter, bases: list[str]):
    """A getter that swaps a URL's mirror base for the next one when a mirror fails. Every
    mirror carries the same file at the same path, so the bytes are identical. The last
    mirror's error is the one raised."""
    lock = threading.Lock()

    def get(u: str, rng: str | None = None) -> bytes:
        tail = next((u[len(b):] for b in bases if u.startswith(b)), None)
        if tail is None or len(bases) < 2:
            return getter(u, rng)
        start = next(i for i, b in enumerate(bases) if u.startswith(b))
        order = bases[start:] + bases[:start]
        for i, b in enumerate(order):
            try:
                return getter(b + tail, rng)
            except Exception as exc:  # re-raised unless another mirror is left
                if i == len(order) - 1 or not _fallback_ok(exc):
                    raise
                with lock:
                    get.fallbacks[b] = get.fallbacks.get(b, 0) + 1
        raise AssertionError("unreachable")
    get.fallbacks = {}   # base -> requests that failed there and moved on
    return get


def night_fhours(init: datetime, start: datetime, end: datetime, step: int) -> list[int]:
    """Native-step forecast hours whose valid time lies in [start, end]."""
    first = math.ceil((start - init).total_seconds() / 3600 / step) * step
    out, f = [], max(first, 0)
    while init + timedelta(hours=f) <= end:
        out.append(f)
        f += step
    return out


def plan_cycle(source: str, now: datetime, end: datetime, exists=None, cfg: dict | None = None,
               max_back_h: int = 48) -> datetime | None:
    """Newest cycle that is past its availability time, reaches `end`, and (if `exists` is
    given) has posted its last needed file."""
    s = _src(source, cfg)
    base = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for back in range(0, max_back_h + 1):
        init = base - timedelta(hours=back)
        if init.strftime("%H") not in s["cycles"]:
            continue
        if init + timedelta(hours=float(s["availability_h"])) > now:
            continue
        need = math.ceil((end - init).total_seconds() / 3600 / s["step_h"]) * s["step_h"]
        if need > s["max_fhour"]:
            continue
        first = (s.get("members") or [None])[0]
        found = exists is None
        for b in ([None] if exists is None else mirror_bases(source, init, now, cfg)):
            if found:
                break
            probe = url(source, init, need, first, cfg, base=b)
            probe = probe.replace(".grib2", ".index") if source == "ecmwf" else probe + ".idx"
            try:
                found = exists(probe)   # a refused probe on one mirror tries the next
            except net.Throttled:
                found = False
        if not found:
            continue
        return init
    return None


def inside(window_start: datetime, window_end: datetime, start: datetime, end: datetime) -> bool:
    return window_start >= start and window_end <= end


# ----- GEFS -----------------------------------------------------------------------------
def gefs_jobs(init: datetime, fhours: list[int], start: datetime, end: datetime, texts: dict,
              cfg: dict | None = None, maxima: bool = False,
              instants: bool = True, minima: bool = True) -> list[tuple[str, str, int, str, grib.IdxEntry]]:
    """(member, kind, fhour, url, entry) for every instant and in-night period-min message, plus
    in-window period maxima (kind "max<a>-<b>") when `maxima`."""
    s = _src("gefs", cfg)
    jobs = []
    for mem in s["members"]:
        for f in fhours:
            u = url("gefs", init, f, mem, cfg)
            idx = grib.parse_idx(texts[(mem, f)])
            inst = [e for e in idx if e.var == s["instant"]["var"] and e.level == s["instant"]["level"]
                    and e.forecast == f"{f} hour fcst"]
            if inst and instants:
                jobs.append((mem, "instant", f, u, inst[0]))
            for e in idx:
                for key, tag in (("period_min", "min"), ("period_max", "max")):
                    if (tag == "min" and not minima) or (tag == "max" and not maxima) or key not in s:
                        continue
                    if e.var == s[key]["var"] and e.level == s[key]["level"] and e.forecast.endswith(f"hour {tag} fcst"):
                        a, b = (int(x) for x in e.forecast.split()[0].split("-"))
                        if b == f and inside(init + timedelta(hours=a), init + timedelta(hours=b), start, end):
                            jobs.append((mem, f"{tag}{a}-{b}", f, u, e))
    return jobs


# ----- ECMWF ----------------------------------------------------------------------------
def parse_ecmwf_index(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def ecmwf_jobs(init: datetime, fhours: list[int], start: datetime, end: datetime, texts: dict,
               cfg: dict | None = None, base: str | None = None, maxima: bool = False,
               instants: bool = True, minima: bool = True) -> list[tuple[str, str, int, str, grib.IdxEntry]]:
    s = _src("ecmwf", cfg)
    jobs = []
    for f in fhours:
        u = url("ecmwf", init, f, cfg=cfg, base=base)
        for row in parse_ecmwf_index(texts[f]):
            if row.get("levtype") != "sfc" or int(row["step"].split("-")[-1]) != f:
                continue
            mem = f"{row['type']}{int(row.get('number', 0)):02d}"
            off, n = int(row["_offset"]), int(row["_length"])
            e = grib.IdxEntry(0, off, off + n - 1, row["date"], row["param"], "sfc", row["step"], "")
            if row["param"] == s["instant"]["param"]:
                if instants:
                    jobs.append((mem, "instant", f, u, e))
            elif row["param"] == s["period_min"]["param"]:
                if minima and inside(init + timedelta(hours=f - 3), init + timedelta(hours=f), start, end):
                    jobs.append((mem, f"min{f - 3}-{f}", f, u, e))
            elif maxima and row["param"] == s.get("period_max", {}).get("param"):
                if inside(init + timedelta(hours=f - 3), init + timedelta(hours=f), start, end):
                    jobs.append((mem, f"max{f - 3}-{f}", f, u, e))
    return jobs


# ----- GEPS (Open-Meteo) ----------------------------------------------------------------
def geps_days(end: datetime, now: datetime | None = None, cfg: dict | None = None) -> int:
    """Days of forecast to ask Open-Meteo for so the reply reaches `end` (level 3.5: the request
    was fixed at 3 days, so a window on day 4 or later came back empty)."""
    s = _src("geps", cfg)
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    need = math.ceil((end - now.replace(hour=0, minute=0, second=0, microsecond=0)).total_seconds() / 86400) + 1
    return max(int(s.get("forecast_days_min", 3)), min(int(s["forecast_days_max"]), need))


def geps_url(place: dict, cfg: dict | None = None, end: datetime | None = None, now: datetime | None = None) -> str:
    s = _src("geps", cfg)
    days = geps_days(end, now, cfg) if end else int(s.get("forecast_days_min", 3))
    q = {"latitude": place["lat"], "longitude": place["lon"], "hourly": "temperature_2m",
         "models": s["model"], "timezone": "GMT", "timeformat": "unixtime", "forecast_days": days,
         "temperature_unit": "celsius"}
    return f"{s['url']}?{urllib.parse.urlencode(q)}"


def parse_geps(text: str, start: datetime, end: datetime, step: int = 3) -> dict[str, dict[str, float]]:
    """{member: {valid_utc: K}} at native 3-hourly valid times inside the night only."""
    d = json.loads(text)
    h = d["hourly"]
    out: dict[str, dict[str, float]] = {}
    for i, ts in enumerate(h["time"]):
        t = datetime.fromtimestamp(ts, timezone.utc)
        if t.hour % step or not (start <= t <= end):
            continue
        for key, vals in h.items():
            if not key.startswith("temperature_2m"):
                continue
            mem = "control" if key == "temperature_2m" else key.split("_")[-1]
            v = vals[i]
            if v is not None:
                out.setdefault(mem, {})[utc_text(t)] = units.to_si(v, "degC", "temperature")
    return out


# ----- summary --------------------------------------------------------------------------
def summarize(inst: dict[str, dict[str, float]], period_min: dict[str, list[float]],
              pcts: list[int], thresholds_k: dict[str, float]) -> dict:
    """Percentiles per native valid time, member minima, raw fractions at or below thresholds."""
    times = sorted({t for m in inst.values() for t in m})
    rows = []
    for t in times:
        vals = np.array([m[t] for m in inst.values() if t in m])
        rows.append({"valid_utc": t, "members": int(vals.size),
                     **{f"p{p}_k": round(float(np.percentile(vals, p)), 2) for p in pcts}})
    mins = {}
    for mem, series in inst.items():
        cand = list(series.values()) + period_min.get(mem, [])
        if cand:
            mins[mem] = round(min(cand), 2)
    mv = np.array(list(mins.values())) if mins else np.array([])
    night = {"members": int(mv.size)}
    if mv.size:
        night.update({f"p{p}_k": round(float(np.percentile(mv, p)), 2) for p in pcts})
        night["frac_le"] = {name: round(float((mv <= k + 1e-9).mean()), 3) for name, k in thresholds_k.items()}
    return {"rows": rows, "night_min": night, "member_min_k": mins}


def collect(jobs, msgs, place, decode=grib.point_value, windows: dict | None = None,
            windows_max: dict | None = None):
    """Member values by kind. If `windows` is a dict, period minima are also stored there as
    {member: {window_end_utc: K}} (the backtest needs each window's end; live ignores it).
    Period maxima go only to `windows_max` (same shape), never into the minima."""
    inst: dict[str, dict[str, float]] = {}
    pmin: dict[str, list[float]] = {}
    for (mem, kind, f, u, e), msg in zip(jobs, msgs):
        pv = decode(msg, place["lat"], place["lon"])
        valid = datetime.strptime(pv.valid, "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
        if kind == "instant":
            inst.setdefault(mem, {})[utc_text(valid)] = round(pv.value, 2)
        elif kind.startswith("max"):
            if windows_max is not None:
                windows_max.setdefault(mem, {})[utc_text(valid)] = round(pv.value, 2)
        else:
            pmin.setdefault(mem, []).append(round(pv.value, 2))
            if windows is not None:
                windows.setdefault(mem, {})[utc_text(valid)] = round(pv.value, 2)
    return inst, pmin


def thin_members(jobs: list, max_messages: int) -> tuple[list, int]:
    """Keep whole members, evenly spaced (control first), so the job count fits `max_messages`.
    Returns (jobs, members kept). Every kept member keeps all its steps: thinning never leaves a
    member with holes, and nothing is interpolated."""
    members = sorted({j[0] for j in jobs}, key=lambda m: (not m.startswith("cf"), m))
    if len(jobs) <= max_messages or not members:
        return jobs, len(members)
    per = len(jobs) / len(members)
    keep_n = max(1, int(max_messages // per))
    step = len(members) / keep_n
    keep = {members[int(i * step)] for i in range(keep_n)}
    return [j for j in jobs if j[0] in keep], len(keep)


def member_order(jobs: list) -> list[str]:
    """Members in the order they are fetched: control first, then the rest by name."""
    return sorted({j[0] for j in jobs}, key=lambda m: (not m.startswith("cf"), m))


def fetch_until(jobs: list, deadline: float, workers: int, getter, clock=time.monotonic,
                fetch=grib.fetch_one) -> tuple[list, list[bytes], int]:
    """Fetch whole members, in `member_order`, until `deadline` (a `clock` time) (step 1, 1.6).

    Returns (jobs kept, their messages, members kept). A member counts only when every one of its
    fields arrived, so a stop never leaves a member with holes and nothing is filled in. The pool
    works first-in first-out, so members finish roughly in order. A fetch error on a member that
    would be kept is raised, as `grib.fetch_messages` does."""
    members = member_order(jobs)
    by_m: dict[str, list[int]] = {m: [] for m in members}
    for i, j in enumerate(jobs):
        by_m[j[0]].append(i)
    order = [i for m in members for i in by_m[m]]
    pool = ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        futs = {i: pool.submit(fetch, (jobs[i][3], jobs[i][4]), getter) for i in order}
        wait(list(futs.values()), timeout=max(0.0, deadline - clock()))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    keep: list[int] = []
    for m in members:
        fs = [futs[i] for i in by_m[m]]
        if not all(f.done() and not f.cancelled() for f in fs):
            continue
        for f in fs:
            if f.exception() is not None:
                raise f.exception()
        keep += by_m[m]
    keep.sort()
    kept = len({jobs[i][0] for i in keep})
    return [jobs[i] for i in keep], [futs[i].result() for i in keep], kept


def pull_grib(source: str, init: datetime, start: datetime, end: datetime, place: dict,
              getter=grib.http_get, decode=grib.point_value, max_bytes: int | None = None,
              max_messages: int | None = None, now: datetime | None = None,
              only_valid: set[str] | None = None, maxima: bool = False,
              deadline: float | None = None, clock=time.monotonic, only: str | None = None) -> dict:
    """`only` ("min" or "max"): just the period minima or maxima, a third of the messages (bb.townlive).
    `only_valid` (UTC texts): fetch just the instants at those valid times and no period
    minima; the backtest uses it for its 6-hourly instants (about a fifth of the messages).
    `maxima`: also fetch in-window period maxima, returned as `period_max_end` (4.4a F3).
    `deadline` (a `clock` time; the seats' `bb ens`, step 1 item 1.6): fetch whole members until
    then and keep those (`stopped_at_deadline` says so). None (the K-ville pulls) fetches all."""
    cfg = _cfg()
    s = _src(source, cfg)
    bases = mirror_bases(source, init, now, cfg)
    getter = with_mirrors(getter, bases)
    fhours = night_fhours(init, start, end, s["step_h"])
    if only_valid is not None:
        fhours = [f for f in fhours if utc_text(init + timedelta(hours=f)) in only_valid]
    workers = int(cfg["workers"])
    if source == "gefs":
        keys = [(m, f) for m in s["members"] for f in fhours]
        texts = dict(zip(keys, grib.fetch_text_many([url("gefs", init, f, m, cfg) + ".idx" for m, f in keys], workers, getter)))
        jobs = gefs_jobs(init, fhours, start, end, texts, cfg, maxima=maxima)
    else:
        texts = dict(zip(fhours, grib.fetch_text_many(
            [url("ecmwf", init, f, cfg=cfg, base=bases[0]).replace(".grib2", ".index") for f in fhours], workers, getter)))
        jobs = ecmwf_jobs(init, fhours, start, end, texts, cfg, base=bases[0], maxima=maxima)
    if only_valid is not None:
        jobs = [j for j in jobs if j[1] == "instant"]
    if only:
        jobs = [j for j in jobs if j[1].startswith(only)]
    all_members = len({j[0] for j in jobs})
    kept = all_members
    if max_messages is not None:
        jobs, kept = thin_members(jobs, max_messages)
    planned = sum(e.nbytes or 0 for *_, e in jobs)
    cap = max_bytes if max_bytes is not None else int(cfg["max_bytes"])
    if planned > cap:
        raise OverBudget(f"{source}: {planned / 1e6:.0f} MB over the {cap / 1e6:.0f} MB cap")
    stopped = False
    if deadline is None:
        msgs = grib.fetch_messages([(u, e) for *_, u, e in jobs], workers=workers, getter=getter)
    else:
        before = kept
        jobs, msgs, kept = fetch_until(jobs, deadline, workers, getter, clock)
        stopped = kept < before
    windows: dict = {}
    wmax: dict = {}
    inst, pmin = collect(jobs, msgs, place, decode, windows, wmax)
    extra = {"period_max_end": wmax} if maxima else {}
    return {"source": source, "init_utc": utc_text(init), "native_step_h": s["step_h"], "fhours": fhours,
            "bytes": sum(len(m) for m in msgs), "inst": inst, "period_min": pmin, "period_min_end": windows, **extra,
            "members_available": all_members, "members_kept": kept,
            **({"stopped_at_deadline": True} if stopped else {}),
            "mirror": bases[0], "mirror_fallbacks": dict(getter.fallbacks)}


def parse_geps_meta(text: str) -> dict:
    """Open-Meteo model metadata -> the run it serves (init) and when that run landed."""
    d = json.loads(text)
    init = d.get("last_run_initialisation_time")
    avail = d.get("last_run_availability_time")
    if not isinstance(init, (int, float)) or init <= 0:
        raise ValueError("Open-Meteo metadata has no last_run_initialisation_time")
    out = {"init_utc": utc_text(datetime.fromtimestamp(init, timezone.utc))}
    if isinstance(avail, (int, float)) and avail > 0:
        out["available_utc"] = utc_text(datetime.fromtimestamp(avail, timezone.utc))
    return out


def pull_geps(place: dict, start: datetime, end: datetime, getter=None) -> dict:
    """GEPS members from Open-Meteo, stamped with the run Open-Meteo says it served.

    The metadata is read before and after the data. If the run changed in between (a new
    cycle landed mid-call) the pull repeats, up to `meta_tries`; if it never settles, or the
    metadata can't be read, `init_utc` stays None and `gap` says why.
    """
    cfg = _cfg()
    s = _src("geps", cfg)
    sess = None if getter else net.default()

    def get(u: str) -> str:
        return (getter(u, None) if getter else sess.get(u, weight=s["weight"])).decode()

    gap, init, avail, inst = None, None, None, {}
    for _ in range(max(1, int(s.get("meta_tries", 2)))):
        try:
            before = parse_geps_meta(get(s["meta_url"]))
        except (ValueError, KeyError) as exc:
            before, gap = None, f"geps: metadata unreadable ({exc})"
        inst = parse_geps(get(geps_url(place, cfg, end)), start, end, s["step_h"])
        if not inst and end > datetime.now(timezone.utc) + timedelta(days=int(s["forecast_days_max"])):
            gap = f"geps: the window ends past Open-Meteo's {s['forecast_days_max']}-day range"
        if before is None:
            break
        try:
            after = parse_geps_meta(get(s["meta_url"]))
        except (ValueError, KeyError) as exc:
            gap = f"geps: metadata unreadable ({exc})"
            break
        if after["init_utc"] == before["init_utc"]:
            init, avail, gap = before["init_utc"], before.get("available_utc"), None
            break
        gap = f"geps: run changed during the pull ({before['init_utc']} -> {after['init_utc']})"
    out = {"source": "geps", "init_utc": init, "native_step_h": s["step_h"], "inst": inst, "period_min": {}}
    if avail:
        out["available_utc"] = avail
    if gap:
        out["gap"] = gap
    return out
