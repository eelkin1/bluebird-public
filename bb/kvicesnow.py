"""Ice and snow paths for K-ville nights the NBM core can't reach (nights 3-7), from ensemble members.

For one night window W (18:00 local to the shift start S) and one run, each member gets two events:

- snow: liquid precipitation x snow fraction x snow_ratio summed over W >= 2 in of snow;
  GEFS: APCP x CSNOW per native 6-hour bucket (the JC-36 recipe of bb/tripgefs.py);
  ECMWF ENS: the tp increment of each native step x the snow weight of ptype at the step's end.
- ice: any bucket or step with >= 0.01 in of liquid falling as freezing rain or drizzle
  (GEFS APCP x CFRZR; ECMWF tp increment with ptype freezing rain or freezing drizzle).

A bucket counts when its span overlaps W by at least `min_overlap_h`; values are never interpolated
across a model's native step. p = share of members with the event; GEFS and ECMWF may be pooled as
one member set. Nothing is fitted. Units: metres of snow, millimetres of liquid, inside the code.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bb import config, ens, grib


def cfg() -> dict:
    return config.load("kville")["grace_paths"]["ens"]


# ----- which native steps cover the window -------------------------------------------------------
def gefs_buckets(init: datetime, a: datetime, b: datetime, c: dict | None = None) -> list[int]:
    """"""
    c = c or cfg()
    step = int(c["gefs"]["piece_h"])
    return _overlapping(init, a, b, [f for f in range(step, int(c["gefs"]["max_fhour"]) + 1, step)], c)


def gefs_files(pieces: list[int]) -> list[int]:
    """Forecast hours to read for these pieces. GEFS files at hours 3, 9, 15 ... hold the 3-hour
    accumulation and average; files at 6, 12, 18 ... hold the 6-hour one, so the second half of a
    6-hour bucket is that bucket minus the file 3 h earlier (differencing, never interpolation)."""
    return sorted(set(pieces) | {e - 3 for e in pieces if e % 6 == 0})


def piece(by_f: dict[int, dict[str, float]], e: int) -> dict[str, float] | None:
    """One member's 3-hour piece ending at e: APCP (mm) and the CSNOW and CFRZR fractions."""
    keys = ("APCP", "CSNOW", "CFRZR")
    if e not in by_f or any(k not in by_f[e] for k in keys):
        return None
    if e % 6:
        return {k: by_f[e][k] for k in keys}
    h = by_f.get(e - 3)
    if h is None or any(k not in h for k in keys):
        return None
    return {"APCP": max(by_f[e]["APCP"] - h["APCP"], 0.0),
            "CSNOW": _frac(2 * by_f[e]["CSNOW"] - h["CSNOW"]),
            "CFRZR": _frac(2 * by_f[e]["CFRZR"] - h["CFRZR"])}


def ecmwf_steps(c: dict | None = None) -> list[int]:
    """ECMWF ENS native output steps: every 3 h to 144 h, then every 6 h (open data)."""
    e = (c or cfg())["ecmwf"]
    fine, coarse, last = int(e["step_h"]), int(e["step_h_after"]), int(e["max_fhour"])
    return list(range(fine, int(e["fine_until_h"]) + 1, fine)) + \
        list(range(int(e["fine_until_h"]) + coarse, last + 1, coarse))


def ecmwf_buckets(init: datetime, a: datetime, b: datetime, c: dict | None = None) -> list[tuple[int, int]]:
    """(previous step, step) pairs whose span (prev, step] overlaps [a, b]."""
    c = c or cfg()
    steps = ecmwf_steps(c)
    pairs = list(zip([0] + steps[:-1], steps))
    keep = set(_overlapping(init, a, b, steps, c, prev={s: p for p, s in pairs}))
    return [(p, s) for p, s in pairs if s in keep]


def _overlapping(init, a, b, ends, c, prev=None) -> list[int]:
    need = timedelta(hours=float(c["min_overlap_h"]))
    out = []
    for f in ends:
        lo = init + timedelta(hours=(prev[f] if prev else f - int(c["gefs"]["piece_h"])))
        hi = init + timedelta(hours=f)
        if min(hi, b) - max(lo, a) >= need:
            out.append(f)
    return out


# ----- member events -----------------------------------------------------------------------------
def gefs_events(vals: dict[str, dict[int, dict[str, float]]], pieces: list[int],
                c: dict | None = None) -> dict[str, dict]:
    """vals[member][f] = {"APCP": mm, "CSNOW": 0-1, "CFRZR": 0-1} for gefs_files(pieces). Snow is summed
    over the pieces; ice is the freezing liquid summed over the pieces (0.01 in over the night). A member
    missing a piece is left out. Dropping pieces can only lower a member's totals (test)."""
    c = c or cfg()
    ratio, ice_mm = float(c["snow_ratio"]), float(c["ice_event_mm"])
    out = {}
    for m, by_f in vals.items():
        ps = [piece(by_f, e) for e in pieces]
        if not pieces or any(p is None for p in ps):
            continue
        snow = sum(p["APCP"] / 1000.0 * p["CSNOW"] * ratio for p in ps)
        frz = sum(p["APCP"] * p["CFRZR"] for p in ps)
        out[m] = {"snow_m": snow, "ice": frz >= ice_mm - 1e-9, "frz_mm": frz}
    return out


def ecmwf_events(vals: dict[str, dict[int, dict[str, float]]], pairs: list[tuple[int, int]],
                 c: dict | None = None) -> dict[str, dict]:
    """vals[member][step] = {"tp": metres accumulated since the run start, "ptype": code}.
    Step 0 needs no tp (it is 0). A member missing a needed value is left out."""
    c = c or cfg()
    e = c["ecmwf"]
    snow_w = {int(k): float(v) for k, v in e["snow_ptypes"].items()}
    ice_codes = {int(k) for k in e["ice_ptypes"]}
    ratio, ice_mm = float(c["snow_ratio"]), float(c["ice_event_mm"])
    out = {}
    for m, by_s in vals.items():
        def tp(s):
            return 0.0 if s == 0 else by_s.get(s, {}).get("tp")
        if not pairs or any(tp(p) is None or tp(s) is None or "ptype" not in by_s.get(s, {}) for p, s in pairs):
            continue
        snow, ice = 0.0, False
        for p, s in pairs:
            liq_mm = max(tp(s) - tp(p), 0.0) * 1000.0
            code = int(round(by_s[s]["ptype"]))
            snow += liq_mm / 1000.0 * snow_w.get(code, 0.0) * ratio
            ice = ice or (code in ice_codes and liq_mm >= ice_mm - 1e-9)
        out[m] = {"snow_m": snow, "ice": ice}
    return out


def _frac(x: float) -> float:
    return min(max(x, 0.0), 1.0)


def shares(events: dict[str, dict], c: dict | None = None) -> dict:
    """{p_snow_2in, p_ice_001in, n}: the share of members with each event (None with no members)."""
    c = c or cfg()
    n = len(events)
    if not n:
        return {"p_snow_2in": None, "p_ice_001in": None, "n": 0}
    thr = float(c["snow_event_m"])
    return {"p_snow_2in": sum(1 for v in events.values() if v["snow_m"] >= thr - 1e-9) / n,
            "p_ice_001in": sum(1 for v in events.values() if v["ice"]) / n, "n": n}


def pool(*sets: tuple[str, dict[str, dict]]) -> dict[str, dict]:
    """Several sources' member events as one member set, keys prefixed by source."""
    return {f"{src}:{m}": v for src, evs in sets for m, v in evs.items()}


# ----- pulls (network; getters are injectable for the recorded-fixture tests) ------------------
GEFS_FIELDS = ("APCP", "CSNOW", "CFRZR")


def gefs_pull(init: datetime, a: datetime, b: datetime, place: dict, getter=grib.http_get,
              decode=grib.point_value, c: dict | None = None) -> dict[str, dict[int, dict[str, float]]]:
    c = c or cfg()
    return gefs_pull_hours(init, gefs_files(gefs_buckets(init, a, b, c)), place, getter, decode, c)


def gefs_pull_hours(init: datetime, hours: list[int], place: dict, getter=grib.http_get,
                    decode=grib.point_value, c: dict | None = None) -> dict[str, dict[int, dict[str, float]]]:
    """The GEFS buckets ending at `hours` for every member (several nights share one call)."""
    c = c or cfg()
    mems = ens._src("gefs")["members"]
    keys = [(m, f) for m in mems for f in hours]
    texts = grib.fetch_text_many([ens.url("gefs", init, f, m) + ".idx" for m, f in keys], int(c["workers"]),
                                 lambda u, r=None: _safe(getter, u))
    jobs = []
    for (m, f), t in zip(keys, texts):
        step = 3 if f % 6 else 6          # the file's own accumulation span
        for e in grib.parse_idx(t) if t else []:
            want = {"APCP": f"{f - step}-{f} hour acc fcst", "CSNOW": f"{f - step}-{f} hour ave fcst",
                    "CFRZR": f"{f - step}-{f} hour ave fcst"}
            if e.level == "surface" and want.get(e.var) == e.forecast:
                jobs.append(((m, f, e.var), ens.url("gefs", init, f, m), e))
    msgs = grib.fetch_messages([(u, e) for _, u, e in jobs], int(c["workers"]), getter)
    vals: dict = {}
    for (key, _, _), msg in zip(jobs, msgs):
        m, f, var = key
        vals.setdefault(m, {}).setdefault(f, {})[var] = decode(msg, place["lat"], place["lon"]).value
    return vals


def ecmwf_pull(init: datetime, a: datetime, b: datetime, place: dict, getter=grib.http_get,
               decode=grib.point_value, now: datetime | None = None,
               c: dict | None = None) -> dict[str, dict[int, dict[str, float]]]:
    c = c or cfg()
    pairs = ecmwf_buckets(init, a, b, c)
    steps = sorted({s for p, s in pairs} | {p for p, s in pairs if p})
    bases = ens.mirror_bases("ecmwf", init, now)
    get = ens.with_mirrors(getter, bases)
    texts = grib.fetch_text_many([ens.url("ecmwf", init, s, base=bases[0]).replace(".grib2", ".index")
                                  for s in steps], int(c["workers"]), lambda u, r=None: _safe(get, u))
    need = {s: ({"tp"} | ({"ptype"} if s in {x for _, x in pairs} else set())) for s in steps}
    jobs = []
    for s, t in zip(steps, texts):
        u = ens.url("ecmwf", init, s, base=bases[0])
        for row in ens.parse_ecmwf_index(t) if t else []:
            if row.get("levtype") != "sfc" or row.get("type") != "pf" or row.get("param") not in need[s]:
                continue
            if int(str(row["step"]).split("-")[-1]) != s:
                continue
            off, n = int(row["_offset"]), int(row["_length"])
            e = grib.IdxEntry(0, off, off + n - 1, row["date"], row["param"], "sfc", str(row["step"]), "")
            jobs.append(((f"pf{int(row['number']):02d}", s, row["param"]), u, e))
    msgs = grib.fetch_messages([(u, e) for _, u, e in jobs], int(c["workers"]), get)
    vals: dict = {}
    for (key, _, _), msg in zip(jobs, msgs):
        m, s, var = key
        vals.setdefault(m, {}).setdefault(s, {})[var] = decode(msg, place["lat"], place["lon"]).value
    return vals


def _safe(get, u: str) -> bytes:
    """A missing index (404, network error) is an empty one: that member or step is left out."""
    try:
        return get(u, None)
    except OSError:
        return b""


def night_paths(init_gefs: datetime | None, init_ecmwf: datetime | None, a: datetime, b: datetime,
                place: dict, getter=grib.http_get, decode=grib.point_value,
                now: datetime | None = None) -> dict:
    """Both pulls for one night -> {p_snow_2in, p_ice_001in, n, sources, by_source}."""
    c = cfg()
    by, sets = {}, []
    if init_gefs is not None:
        ev = gefs_events(gefs_pull(init_gefs, a, b, place, getter, decode, c), gefs_buckets(init_gefs, a, b, c), c)
        by["gefs"] = dict(shares(ev, c), init_utc=ens.utc_text(init_gefs))
        sets.append(("gefs", ev))
    if init_ecmwf is not None:
        ev = ecmwf_events(ecmwf_pull(init_ecmwf, a, b, place, getter, decode, now, c), ecmwf_buckets(init_ecmwf, a, b, c), c)
        by["ecmwf"] = dict(shares(ev, c), init_utc=ens.utc_text(init_ecmwf))
        sets.append(("ecmwf", ev))
    use = [s for s in sets if s[1]] if c.get("pool", True) else [s for s in sets if s[1]][:1]
    out = shares(pool(*use), c)
    out["sources"] = [s for s, _ in use]
    out["by_source"] = by
    return out


def utc(y, mo, d, h=0) -> datetime:      # small helper for callers and tests
    return datetime(y, mo, d, h, tzinfo=timezone.utc)
