"""One morning's evidence, from free public archives, cut at the issue time. Every file's own posting time is checked and kept.
    uv run --frozen python study/pull.py [STAMP ...]    (no stamp: every morning still missing; safe to stop and start again)"""
import concurrent.futures as cf
import json
import math
import pickle
import re
import sys
import threading
import urllib.error
from datetime import datetime, timedelta

import eccodes
import numcodecs
import numpy as np
from lib import CFG, DATA, UTC, ec_posted, get, plan, posted, when
from places import BY, PLACES

from bb import ens, grib

AFOS = "https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
ECM = "https://storage.googleapis.com/ecmwf-open-data"
NBM = "https://noaa-nbm-grib2-pds.s3.amazonaws.com"
IX = {p[0]: i for i, p in enumerate(PLACES)}


class Late(Exception):
    """A file that had not been posted by the issue time."""


IDX: dict = {}
ONCE = threading.Lock()


def values(msg) -> list[float]:
    """The message's nearest-gridpoint value at every place."""
    g = eccodes.codes_new_from_message(msg)
    try:
        key = tuple(eccodes.codes_get(g, k) for k in ("Ni", "Nj", "latitudeOfFirstGridPointInDegrees", "longitudeOfFirstGridPointInDegrees", "jScansPositively"))
        with ONCE:                       # worked out once per grid, not once per download
            if key not in IDX:
                la, lo = (eccodes.codes_get_array(g, k) for k in ("latitudes", "longitudes"))
                IDX[key] = [int(np.argmin((la - p[2]) ** 2 + (((lo - p[3] + 180) % 360 - 180) * math.cos(math.radians(p[2]))) ** 2)) for p in PLACES]
        return [float(v) for v in eccodes.codes_get_double_elements(g, "values", IDX[key])]
    finally:
        eccodes.codes_release(g)


POOL = cf.ThreadPoolExecutor(24)              # kept for the whole run, so its connections are too


def pooled(fn, jobs):
    return list(POOL.map(fn, jobs))


def gefs(init, want, now):
    mem = ens._src("gefs")["members"]
    fhs = sorted({f for v in want.values() for f in v[2]})
    urls = [(m, f, ens.url("gefs", init, f, m)) for m in mem for f in fhs]
    late = max(posted(u) for m, f, u in urls if f == fhs[-1] and m in (mem[0], mem[-1]))
    if late > now:
        raise Late(f"gefs {init} {late}")
    idx = pooled(lambda x: grib.parse_idx(get(x[2] + ".idx").decode()), urls)
    jobs = [((tag, m, f), u, e[0].range_header()) for (m, f, u), ix in zip(urls, idx) for tag, (var, lev, fl, kind) in want.items() if f in fl
            for e in [[e for e in ix if e.var == var and e.level == lev and kind in e.forecast]] if e]
    return dict(pooled(lambda j: (j[0], values(get(j[1], j[2]))), jobs)), late


def ecmwf(init, want, now):
    fhs = sorted({f for v in want.values() for f in v[1]})
    jobs, late = [], None
    for f in fhs:
        u = ens.url("ecmwf", init, f, base=ECM)
        t = ec_posted(init, f)
        if t > now:
            raise Late(f"ecmwf {init} f{f} {t}")
        late = max(late or t, t)
        for r in ens.parse_ecmwf_index(get(u.replace(".grib2", ".index")).decode()):
            for tag, (par, fl) in want.items():
                if f in fl and r.get("levtype") == "sfc" and r["param"] == par and int(r["step"].split("-")[-1]) == f:
                    jobs.append(((tag, f"{r['type']}{r.get('number', '0')}", f), u, f"bytes={r['_offset']}-{r['_offset'] + r['_length'] - 1}"))
    return dict(pooled(lambda j: (j[0], values(get(j[1], j[2]))), jobs)), late


def aifs(init, now):
    """The European AI model's single run (version 2, on every morning of the study), every six hours: {(field, hour): airports}."""
    base = f"{ECM}/{init:%Y%m%d}/{init:%H}z/aifs-single/0p25/oper/{init:%Y%m%d%H}0000-%dh-oper-fc"
    fhs, want, jobs = range(6, 133, 6), {"2t": "t", "tp": "p", "10u": "u", "10v": "v", "tcc": "c"}, []
    late = max(pooled(lambda f: posted(f"{base % f}.grib2"), fhs))
    if late > now:
        raise Late(f"aifs {init} {late}")
    for f, ix in zip(fhs, pooled(lambda f: get(f"{base % f}.index").decode(), fhs)):
        jobs += [((want[r["param"]], f), f"{base % f}.grib2", f"bytes={r['_offset']}-{r['_offset'] + r['_length'] - 1}") for r in ens.parse_ecmwf_index(ix) if r.get("levtype") == "sfc" and r["param"] in want]
    return dict(pooled(lambda j: (j[0], values(get(j[1], j[2]))), jobs)), late


def gfs(init, now, ahead=0, want=("t", "u", "v", "p")):
    """Its six-hourly numbers for the same clock times whichever run it is: `ahead` is how many hours before the 06Z run this one started, and the hours are counted from 06Z."""
    base = f"https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{init:%Y%m%d}/{init:%H}/atmos/gfs.t{init:%H}z.pgrb2.0p25.f"
    fhs = range(6, 67, 6)
    late = posted(f"{base}{66 + ahead:03d}")
    if late > now:
        raise Late(f"gfs {init} {late}")
    want = {k: v for k, v in {"t": ("TMP", "2 m above ground"), "u": ("UGRD", "10 m above ground"), "v": ("VGRD", "10 m above ground"), "p": ("APCP", "surface")}.items() if k in want}
    jobs = []
    for h in fhs:
        f = h + ahead
        ix = grib.parse_idx(get(f"{base}{f:03d}.idx").decode())
        for tag, (var, lev) in want.items():
            e = [e for e in ix if e.var == var and e.level == lev and (tag != "p" or f"{f - 6}-{f} hour" in e.forecast)]
            if e:
                jobs.append(((tag, h), f"{base}{f:03d}", e[0].range_header()))
    return dict(pooled(lambda j: (j[0], values(get(j[1], j[2]))), jobs)), late


def hrrr_xy(lat, lon):
    """The grid cell of the HRRR's Lambert grid (3 km, 38.5 N, 97.5 W, sphere of 6371.229 km)."""
    r = 6371229.0
    n = math.sin(math.radians(38.5))
    rho = lambda a: r * math.cos(math.radians(38.5)) / n * (math.tan(math.pi / 4 + math.radians(38.5) / 2) / math.tan(math.pi / 4 + math.radians(a) / 2)) ** n  # noqa: E731
    xy = lambda a, o: (rho(a) * math.sin(n * math.radians(o + 97.5)), rho(38.5) - rho(a) * math.cos(n * math.radians(o + 97.5)))  # noqa: E731
    x0, y0 = xy(21.138123, -122.719528)
    x, y = xy(lat, lon)
    return round((x - x0) / 3000), round((y - y0) / 3000)


def hrrr(init, now, fields="tuvpgc"):
    """The University of Utah's copy of the HRRR: one small piece holds every hour near a place."""
    late = posted(f"https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{init:%Y%m%d}/conus/hrrr.t{init:%H}z.wrfsfcf48.grib2.idx")
    if late > now:
        raise Late(f"hrrr {init} {late}")
    root = f"https://hrrrzarr.s3.amazonaws.com/sfc/{init:%Y%m%d}/{init:%Y%m%d}_{init:%H}z_fcst.zarr"
    want = {"t": "2m_above_ground/TMP", "u": "10m_above_ground/UGRD", "v": "10m_above_ground/VGRD", "p": "surface/APCP_1hr_acc_fcst", "g": "surface/GUST", "c": "surface/CAPE"}
    want = {k: v for k, v in want.items() if k in fields}
    types = {}
    for tag, v in want.items():
        types[tag] = json.loads(get(f"{root}/{v}/{v}/.zarray"))

    def one(j):
        st, tag, v = j
        x, y = hrrr_xy(BY[st][2], BY[st][3])
        z = types[tag]
        nt, cy, cx = z["chunks"]
        a = np.frombuffer(numcodecs.get_codec(z["compressor"]).decode(get(f"{root}/{v}/{v}/0.{y // cy}.{x // cx}")), dtype=z["dtype"]).reshape(nt, cy, cx)
        return (st, tag), [float(q) for q in a[:, y % cy, x % cx]]
    return dict(pooled(one, [(p[0], t, v) for p in PLACES for t, v in want.items()])), late


def issued(text, now):
    """The time in a bulletin's own heading, such as FPUS51 KBOX 240812: day, hour and minute UTC."""
    m = re.search(r"^F[OX]US\d\d K\w{3} (\d\d)(\d\d)(\d\d)", text, re.M)
    return m and next((x for n in (-1, 0, 1) if (x := (now + timedelta(days=n)).replace(hour=int(m[2]), minute=int(m[3]))).day == int(m[1])), None)


def texts(kind, offices, now):
    """The newest bulletin of each office at the issue time, asked for in one request."""
    a = now - timedelta(hours=16)
    q = "&".join(f"pil={kind}{w}" for w in offices)
    got = get(f"{AFOS}?{q}&sdate={a:%Y-%m-%dT%H:%MZ}&edate={now:%Y-%m-%dT%H:%MZ}&fmt=text&limit=999").decode("utf-8", "replace")
    out = {w: "" for w in offices}
    for t in got.replace("\x03", "").split("\x01"):     # newest first
        pil = next((ln.strip() for ln in t.splitlines()[:6] if ln.startswith(kind)), "")[3:]
        if pil in out and not out[pil] and (made := issued(t, now)) and made <= now:       # a few carry a time minutes after they were sent: those count as later
            out[pil] = t
    return out


def bulletin(prod, c) -> dict:
    """One Blend text run: every place's block, cut out of the national file."""
    u = f"{NBM}/blend.{c:%Y%m%d}/{c:%H}/text/blend_{prod}tx.t{c:%H}z"
    t, b, out = posted(u), get(u), {}
    for p in PLACES:
        i = b.find(f"\n K{p[0]} ".encode())
        if i >= 0:
            out[p[0]] = b[i + 1:i + 12000].decode("utf-8", "replace").split("\n K")[0].rstrip()
    return {"cycle": c, "posted": t, "text": out}


def blend(now, later=True):
    """The Blend's run of 07Z (the newest with percentiles at the cut-off), its newest run posted by the cut-off, and the two later big runs, which only the grading sees (a live morning, `later=False`, has neither yet)."""
    d0, out = now.replace(hour=0, minute=0), {}
    for name, h in (("07", 7), ("13", 13), ("19", 19)) if later else (("07", 7),):
        for prod in ("nbs", "nbe", "nbp"):
            out[prod, name] = bulletin(prod, d0 + timedelta(hours=h))
    for prod in ("nbs", "nbe"):
        for back in range(1, 5):
            c = now.replace(minute=0) - timedelta(hours=back - 1)
            try:
                if posted(f"{NBM}/blend.{c:%Y%m%d}/{c:%H}/text/blend_{prod}tx.t{c:%H}z") > now:
                    continue
            except Exception:  # noqa: BLE001 - no bulletin that hour
                continue
            out[prod, "new"] = bulletin(prod, c)
            break
    return out


def blend_before(now):
    """Two earlier Blend runs, 01Z today and 19Z yesterday: how its numbers have been moving."""
    d0, out = now.replace(hour=0, minute=0), {}
    for name, c in (("01", d0 + timedelta(hours=1)), ("-19", d0 - timedelta(hours=5))):
        for prod in ("nbs", "nbe", "nbp"):
            try:
                out[prod, name] = bulletin(prod, c)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                continue                                        # lost by the archive, as above
            if out[prod, name]["posted"] > now:
                raise Late(f"blend {c}")
    return out


NATIONAL = {"PMDSPD": "FXUS01", "QPFERD": "FOUS30", "QPFHSD": "FOUS11", "SWODY1": "ACUS01", "SWODY2": "ACUS02", "SWODY3": "ACUS03"}     # the national centers' short-range, heavy-rain, heavy-snow and thunderstorm discussions
CLOCK = re.compile(r"^\s*(\d{1,2})(\d\d) (AM|PM) ([ECMP])([DS])T \w{3} (\w{3}) (\d\d?) (\d{4})", re.M | re.I)


def stamps(text, now) -> list[datetime]:
    """Every time a bulletin gives for itself: its heading's, and the clock written in it."""
    out = []
    if m := re.search(r"^[A-Z]{4}\d\d K\w{3} (\d\d)(\d\d)(\d\d)", text, re.M):
        out += [x for n in (-1, 0, 1) if (x := (now + timedelta(days=n)).replace(hour=int(m[2]), minute=int(m[3]))).day == int(m[1])][:1]
    if c := CLOCK.search(text):
        year = c[8] if abs(int(c[8]) - now.year) < 2 else now.year          # one forecaster typed 3366; the heading above still has to agree
        t = datetime.strptime(f"{c[6]} {c[7]} {year} {int(c[1]) % 12 + 12 * (c[3].upper() == 'PM')}:{c[2]}", "%b %d %Y %H:%M").replace(tzinfo=UTC)
        out.append(t + timedelta(hours={"E": 5, "C": 6, "M": 7, "P": 8}[c[4].upper()] - (c[5].upper() == "D")))
    return out


def newest(pils, now, back) -> dict:
    """The newest bulletin of each name that was out, by its heading and by its own clock, a little before the cut-off. The archive keeps no arrival times, so the last minutes are left out."""
    cut, q, out = now - timedelta(minutes=CFG["text_lag_min"]), "&".join(f"pil={p}" for p in pils), {}
    got = get(f"{AFOS}?{q}&sdate={now - timedelta(hours=back):%Y-%m-%dT%H:%MZ}&edate={cut:%Y-%m-%dT%H:%MZ}&fmt=text&limit=9999").decode("utf-8", "replace")
    for t in got.replace("\x03", "").split("\x01"):
        pil = next((ln.strip() for ln in t.splitlines()[:6] if ln.strip() in pils), None)
        made = stamps(t, now)
        if pil and made and max(made) <= cut and (pil not in out or max(made) > out[pil][0]):
            out[pil] = (max(made), t)
    return out


def quarter(now, later=True) -> tuple:
    """The Blend's own chance of a quarter inch in the 12 hours of each heavy-rain question, off its probability grids (runs of 00, 12 and 18Z; the grids come out seven hours after the run, so 00Z is the newest at the cut-off, and the later two only the grading sees)."""
    d0, jobs, late = now.replace(hour=0, minute=0), [], None
    for run in (0, 12, 18) if later else (0,):
        for d in CFG["leads"]["heavy"]:
            h = 24 * d + 24 - run
            u = f"{NBM}/blend.{d0:%Y%m%d}/{run:02d}/qmd/blend.t{run:02d}z.qmd.f{h:03d}.co.grib2"
            e = [e for e in grib.parse_idx(get(u + ".idx").decode()) if e.var == "APCP" and e.forecast.startswith(f"{h - 12}-{h} hour acc") and e.extra.startswith("prob >6.35")]
            jobs.append(((run, d), u, e[0].range_header()))
            if run == 0:
                late = max(late or posted(u), posted(u))
    if late > now:
        raise Late(f"blend grids {late}")
    return dict(pooled(lambda j: (j[0], values(get(j[1], j[2]))), jobs)), late


def windows(kind, step):
    """Forecast hours of the 00Z runs that fill each question's window: rain 12Z to 00Z, high 12Z to 06Z, low 00Z to 18Z (the Blend's own definitions)."""
    a, b = {"rain": (12, 24), "high": (12, 30), "low": (0, 18)}[kind]
    return {d: list(range(24 * d + a + step, 24 * d + b + 1, step)) for d in CFG["leads"][kind]}


def flat(d, plus=0):
    return sorted({f + plus for v in d.values() for f in v})


def pull(m):
    stamp, now, live = m["stamp"], when(m["stamp"]), m["kind"] == "live"          # live: today's own morning (bb.beside), whose later Blend runs don't exist yet
    d0 = now.replace(hour=0, minute=0)
    f = DATA / "raw" / f"{stamp}.pkl"
    f.parent.mkdir(parents=True, exist_ok=True)
    raw = pickle.loads(f.read_bytes()) if f.exists() else {"posted": {}}

    def step(k, fn, dated=False, older=False):
        if k not in raw:
            try:
                got = fn()
            except urllib.error.HTTPError as e:
                if not older or e.code != 404:
                    raise
                got, dated = {}, False                          # the archive lost this older run, which only says how a model has been moving: the page leaves that trend out
            if dated:
                got, raw["posted"][k] = got
                got = {a: np.array(v, dtype=np.float32) for a, v in got.items()}
            raw[k] = got
            q = f.with_suffix(".part")
            q.write_bytes(pickle.dumps(raw))
            q.replace(f)
    step("gefs", lambda: gefs(d0, {"rain": ("APCP", "surface", flat(windows("rain", 6)), "acc"), "high": ("TMAX", "2 m above ground", flat(windows("high", 6)), "max"), "low": ("TMIN", "2 m above ground", flat(windows("low", 6)), "min")}, now), True)
    ends = sorted({24 * d + h for d in CFG["leads"]["rain"] for h in (12, 24)})
    step("ec", lambda: ecmwf(d0, {"rain": ("tp", ends), "high": ("mx2t3", flat(windows("high", 3))), "low": ("mn2t3", flat(windows("low", 3)))}, now), True)
    step("gefs_prev", lambda: gefs(d0 - timedelta(hours=12), {"rain": ("APCP", "surface", [54, 60], "acc"), "high": ("TMAX", "2 m above ground", [54, 60, 66], "max")}, now), True)
    c = d0 + timedelta(hours=6)
    step("gfs", lambda: gfs(c, now), True)
    step("hrrr", lambda: hrrr(c, now), True)
    step("blend", lambda: blend(now, not live))
    step("quarter", lambda: quarter(now, not live), True)
    step("pfm", lambda: texts("PFM", sorted({p[4] for p in PLACES}), now))
    if m["kind"] != "winter":
        step("aifs", lambda: aifs(d0, now), True)
        for k, h in (("00", 6), ("-18", 12)):               # the same model's runs six and twelve hours before its newest
            step(f"gfs{k}", lambda h=h: gfs(c - timedelta(hours=h), now, h, ("t", "p")), True, True)
            step(f"hrrr{k}", lambda h=h: hrrr(c - timedelta(hours=h), now, "tp"), True, True)
        step("blend_before", lambda: blend_before(now))
        if live:
            return m["places"]                                      # the code reads no discussions
        step("national", lambda: newest(list(NATIONAL), now, 14))
        step("taf", lambda: newest([f"TAF{p[0]}" for p in PLACES], now, 12))
    if m["places"] and m["kind"] != "winter":
        step("afd", lambda: texts("AFD", sorted({BY[s][4] for s in m["places"]}), now))
    return m["places"]


def done(stamp) -> bool:
    return (DATA / "raw" / f"{stamp}.ok").exists()


def one(m):
    try:
        P = pull(m)
        (DATA / "raw" / f"{m['stamp']}.ok").write_text(json.dumps(P))
        return m["stamp"], " ".join(P), True
    except Exception as e:  # noqa: BLE001 - one morning failing never stops the rest; running it again picks it up
        return m["stamp"], f"not yet: {type(e).__name__} {str(e)[:160]}", False


def main(stamps, jobs=4):
    M = [m for m in plan()["mornings"] if (m["stamp"] in stamps if stamps else not done(m["stamp"]))]
    bad = 0
    with cf.ProcessPoolExecutor(jobs) as ex:
        for n, r in enumerate(cf.as_completed([ex.submit(one, m) for m in M]), 1):
            stamp, what, ok = r.result()
            bad += not ok
            print(f"{n}/{len(M)} {stamp} {what}", flush=True)
    return bad


if __name__ == "__main__":
    sys.exit(1 if main(sys.argv[1:]) else 0)
