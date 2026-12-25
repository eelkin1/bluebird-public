"""- European: ECMWF's open data (data.ecmwf.int, then its mirrors). Precipitation runs on from the start of the forecast, so a
  window is its last step less its first. Gusts are the peaks the file gives at each step: of the last hour to 90 h, the last
  3 hours to 144 h and the last 6 beyond, so inside 90 h a peak between steps can be missed.
- Canadian: the members Canada shares through NOAA (NOMADS, `cmce`), whole 6-hour blocks. These files carry no gusts.
- American, gusts only: NOAA's own files.

Same models and same runs as Open-Meteo's copies, read at the nearest grid point; nothing is interpolated. Members are read
whole until the time limit; one that fails is left out, and an entry says how many it has. Too few is a gap, never a thin vote.
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone

from bb import cards, config, ens, grib, net

UTC = timezone.utc


SNOW = "its own snow is counted another way, so it isn't swapped in"


class Gap(OSError):
    pass


def cfg() -> dict:
    return config.load("natens")


def _fetch(url: str, rng: str | None = None) -> bytes:
    return net.default().get(url, rng, cache=False)


def split_messages(blob: bytes) -> list[bytes]:
    """The whole GRIB2 messages at the front of a byte range (each says its own length); a cut-off last one is dropped."""
    out, i = [], 0
    while blob[i:i + 4] == b"GRIB" and len(blob) >= i + 16:
        n = int.from_bytes(blob[i + 8:i + 16], "big")
        if n < 20 or i + n > len(blob):
            break
        out.append(blob[i:i + n])
        i += n
    return out


def newest(c: dict, now: datetime, there) -> datetime:
    base = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    for back in range(int(c["max_back_h"]) + 1):
        t = base - timedelta(hours=back)
        if t.hour in c["cycles"] and t + timedelta(hours=float(c["after_h"])) <= now and there(t):
            return t
    raise Gap("no whole run there yet")


def _exists(url: str, get) -> bool:
    try:
        return bool(get(url, "bytes=0-99"))
    except net.Throttled:
        raise
    except OSError:
        return False


def _ends(init: datetime, ev, c: dict) -> list[tuple[int, int]]:
    """(last hour, length) of each whole native block inside the window. A window that began before the run is not read here."""
    from bb import snowfamilies
    slack = float(c.get("slack_h", snowfamilies.SLACK_H))
    if ev.start < init - timedelta(hours=slack):
        raise Gap("the window began before the run")
    got = snowfamilies.block_ends(init, ev.start, ev.end, c["native"], slack)
    if got is None:
        raise Gap(f"the window ends past the run's {c['native'][-1][1]} h reach")
    if not got:
        raise Gap("no whole native block fits the window")
    over = sum(h for _, h in got) - (ev.end - ev.start).total_seconds() / 3600
    if "over_h" in c and over > float(c["over_h"]):
        raise Gap("its 6-hour blocks are too long for this window")
    return [(int((e - init).total_seconds() // 3600), h) for e, h in got]


def _whole(jobs: list, end: float, get) -> dict:
    """{(member, step): message} for the members whose every piece arrived by `end` (time.monotonic()). A member with a failed
    piece is left out. `jobs`: (member, step, url, entry), member by member, so the early ones finish first."""
    pool = ThreadPoolExecutor(max_workers=int(cfg()["workers"]))
    try:
        futs = [pool.submit(grib.fetch_one, (u, e), get) for _, _, u, e in jobs]
        wait(futs, timeout=max(0.0, end - time.monotonic()))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    got, bad = {}, set()
    for (m, f, _, _), x in zip(jobs, futs):
        if x.done() and not x.cancelled() and x.exception() is None:
            got[(m, f)] = x.result()
        else:
            bad.add(m)
    return {k: v for k, v in got.items() if k[0] not in bad}


def field_of(msg: bytes) -> tuple:
    """(category, number, statistic, first hour, last hour) of one GRIB2 message."""
    import eccodes
    h = eccodes.codes_new_from_message(msg)
    try:
        return tuple(eccodes.codes_get(h, k, int) for k in
                     ("parameterCategory", "parameterNumber", "typeOfStatisticalProcessing", "startStep", "endStep"))
    finally:
        eccodes.codes_release(h)


# `init`, `only`: a run and members named by the caller (bb/stormfresh.py) in place of the newest run and all of them.
# ----- the European ensemble ----------------------------------------------------------------------------------
def ecmwf(ev, now: datetime, get, end: float, decode, init: datetime | None = None, only=None) -> tuple[datetime, list, dict[str, float]]:
    c = cfg()["ecmwf"]
    base = ens.mirror_bases("ecmwf", now, now)
    get = ens.with_mirrors(get, base)

    def index(init: datetime, f: int) -> str:
        return ens.url("ecmwf", init, f, base=base[0]).replace(".grib2", ".index")
    init = init or newest(c, now, lambda t: _exists(index(t, int(c["native"][-1][1])), get))
    ends = _ends(init, ev, c)
    gust = ev.kind == "gust_max"
    if ev.kind not in c["params"]:
        raise Gap(SNOW)
    params = c["params"][ev.kind]
    steps = [f for f, _ in ends] if gust else [f for f in (ends[0][0] - ends[0][1], ends[-1][0]) if f > 0]
    jobs = []
    for f in steps:
        u = ens.url("ecmwf", init, f, base=base[0])
        for r in ens.parse_ecmwf_index(get(index(init, f), None).decode()):
            if r.get("param") in params and r.get("levtype") == "sfc":
                off, mem = int(r["_offset"]), f"{r['type']}{int(r.get('number', 0)):02d}"
                if only and mem not in only:
                    continue
                jobs.append((mem, f, u,
                             grib.IdxEntry(0, off, off + int(r["_length"]) - 1, r["date"], r["param"], "sfc", r["step"], "")))
    jobs.sort(key=lambda j: (not j[0].startswith("cf"), j[0], j[1]))
    got = _whole(jobs, end, get)
    vals: dict[str, dict[int, float]] = {}
    for (m, f), msg in got.items():
        vals.setdefault(m, {})[f] = float(decode(msg, ev.lat, ev.lon).value)
    vals = {m: v for m, v in vals.items() if len(v) == len(steps)}
    if gust:
        return init, ends, {m: max(v.values()) for m, v in vals.items()}
    return init, ends, {m: max(0.0, v[steps[-1]] - (v[steps[0]] if len(steps) == 2 else 0.0)) for m, v in vals.items()}


# ----- the Canadian ensemble ----------------------------------------------------------------------------------
def geps(ev, now: datetime, get, end: float, decode, init: datetime | None = None, only=None) -> tuple[datetime, list, dict[str, float]]:
    c = cfg()["geps"]
    if ev.kind == "gust_max":
        raise Gap("no Canadian vote, because the free copies of that model carry no gusts")
    if ev.kind != "precip_total":
        raise Gap(SNOW)

    def url(init: datetime, m: str, f: int) -> str:
        return c["url"].format(ymd=f"{init:%Y%m%d}", hh=f"{init:%H}", mem=m, f3=f"{f:03d}")
    mems = ["gec00"] + [f"gep{i:02d}" for i in range(1, int(c["perturbed"]) + 1)]
    init = init or newest(c, now, lambda t: _exists(url(t, mems[-1], int(c["native"][-1][1])), get))
    mems = [m for m in mems if not only or m in only]
    ends = _ends(init, ev, c)
    front = grib.IdxEntry(0, 0, int(c["front_bytes"]) - 1, "", "APCP", "surface", "", "")   # the water opens the file
    got = _whole([(m, f, url(init, m, f), front) for m in mems for f, _ in ends], end, get)
    out: dict[str, float] = {}
    for m in mems:
        if not all((m, f) in got for f, _ in ends):
            continue
        tot = 0.0
        for f, h in ends:
            ms = split_messages(got[(m, f)])
            if not ms or field_of(ms[0]) != (*c["water"], f - h, f):
                raise Gap("the Canadian files' layout changed")
            tot += max(0.0, float(decode(ms[0], ev.lat, ev.lon).value)) / 1000.0
        out[m] = tot
    return init, ends, out


# ----- the American ensemble's gusts --------------------------------------------------------------------------
def gefs(ev, now: datetime, get, end: float, decode, init: datetime | None = None, only=None) -> tuple[datetime, list, dict[str, float]]:
    c = cfg()["gefs"]
    if ev.kind != "gust_max":
        raise Gap("only gusts are read here")
    mems = ens._src("gefs")["members"]
    init = init or newest(c, now, lambda t: _exists(ens.url("gefs", t, int(c["native"][-1][1]), mems[-1]) + ".idx", get))
    mems = [m for m in mems if not only or m in only]
    ends = _ends(init, ev, c)
    urls = {(m, f): ens.url("gefs", init, f, m) for m in mems for f, _ in ends}
    jobs = []
    for (m, f), text in zip(urls, grib.fetch_text_many([u + ".idx" for u in urls.values()], int(cfg()["workers"]), get)):
        e = next((x for x in grib.parse_idx(text) if x.var == "GUST" and x.level == "surface" and x.forecast == f"{f} hour fcst"), None)
        if e is not None:
            jobs.append((m, f, urls[(m, f)], e))
    got = _whole(jobs, end, get)
    return init, ends, {m: max(float(decode(got[(m, f)], ev.lat, ev.lon).value) for f, _ in ends)
                        for m in mems if all((m, f) in got for f, _ in ends)}


_READ: dict = {}                 # this process's reads, and the seconds they took
_SPENT = [0.0]
READ = {"ecmwf": ecmwf, "geps": geps, "gefs": gefs}
WHOSE = {"ecmwf": "ECMWF's own files", "geps": "Canada's files on NOAA's server", "gefs": "NOAA's own files"}


def entry(fam: str, ev, now: datetime, label: str, get=None, limit_s: float | None = None,
          decode=grib.point_value) -> tuple[dict | None, list[str]]:
    """The same entry bb.snowfamilies.one gives, or why not."""
    c = cfg()
    if fam not in READ:
        return None, []
    k, t0 = (fam, ev.kind, ev.lat, ev.lon, ev.start, ev.end), time.monotonic()
    try:
        if get is None and k in _READ:       # another line on the same window: the same members
            init, ends, tot = _READ[k]
        else:
            left = float(c["total_s"]) - _SPENT[0] if get is None else 1e9
            if left <= 0:
                raise Gap("no time left for it in this pull")
            try:
                init, ends, tot = READ[fam](ev, now, get or _fetch, t0 + min(left, float(limit_s or c["limit_s"])), decode)
            finally:
                if get is None:
                    _SPENT[0] += time.monotonic() - t0
            if get is None:
                _READ[k] = init, ends, tot
    except Exception as x:  # noqa: BLE001 - the backup failing leaves the first gap standing
        return None, [f"{fam}: {WHOSE[fam]}: {x}"[:160]]
    if len(tot) < int(c[fam]["least"]):
        return None, [f"{fam}: {WHOSE[fam]}: only {len(tot)} members arrived in time"]
    vals, hit = sorted(tot.values()), sum(1 for v in tot.values() if ev.hit(v))

    def qn(x: float) -> float:          # nearest rank, as bb.snowens
        return round(vals[min(len(vals) - 1, max(0, round(x * (len(vals) - 1))))], 5)
    return {"family": fam, "label": label, "p": hit / len(tot), "n": len(tot), "members_hit": hit, "liquid": ev.kind == "precip_total",
            "init_utc": cards.utc_text(init), "used_start_utc": cards.utc_text(init + timedelta(hours=ends[0][0] - ends[0][1])),
            "used_end_utc": cards.utc_text(init + timedelta(hours=ends[-1][0])),
            "total_p10_m": qn(0.1), "total_p50_m": qn(0.5), "total_p90_m": qn(0.9), "max_member_m": round(vals[-1], 4), "via": "own_files",
            "product": f"{label} members from {WHOSE[fam]}, because Open-Meteo's copy could not be used; whole native blocks"
                       + (", peak gust at the model's own steps (untested)" if ev.kind == "gust_max" else "")}, []
