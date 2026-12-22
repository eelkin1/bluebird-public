"""Context for each app reading (level 4.2 segment 2; Product Document section 19 "Context stored
with each reading"; prereg ops/prereg/4.2-offset.md section 1).

For every filed reading (`bb.readings`), code looks up what other references read at that minute,
never interpolating across a source's native time step (each value is the nearest native time
within that source's tolerance, and the time actually used is stored beside it):

- `krdu_k`: KRDU, the nearest report within 10 minutes (5-minute HFMETAR, routine or special; the
  prereg's reference). 5-minute reports carry whole °C, routine/special reports tenths: the type
  and precision are stored. `krdu_1min_k`: the 1-minute ASOS value at the reading minute (whole
  °F; IEM posts it a day or more late), stored beside, never the prereg reference.
- `rtma_k` / `rtma_kville_gps_k`: hourly RTMA at the arbiter point (ZIP 27708) and the tents,
  nearest analysis hour within 30 minutes. `rtma_ru_k` / `rtma_ru_kville_gps_k`: RTMA rapid update
  (every 15 minutes), nearest within 8 minutes.
- `synoptic`: Synoptic stations within 5 km of the tents, each at its report nearest the minute
  (within 10 minutes).
- `wn3_krdu_k`: WeatherNext 3 station-head 2 m temperature p50 at KRDU (trained to the station),
  and `wn3_surface_k` the 0.1° surface 2 m temperature p50 at the same place (config `wn3_place`;
  WN3 is fetched only at KRDU today, config wn3 fetch.places), both from the newest stored run that covers
  the reading's nearest whole hour (within 30 minutes). This is the run's forecast at that lead,
  not a lead-0 analysis (the free summary layer has lead 0 only at 00/06/12/18Z); run and lead
  are stored. A second reference for the offset (section 19), shown and reported, not fitted.
- `econet_durh_2m_k` / `_9m_k`: empty until the NC State CLOUDS registration exists.

Records go to data/kville/readings_context/<night>/<run>.jsonl (one line per reading per run;
`*.jsonl` merges by union). `merged` takes, per reading and field, the newest non-empty value.
A reading is retried each run until every source answers or it is `final_after_h` old.

    python -m bb.readings context --run RUN [--now UTC] [--offline]
"""

from __future__ import annotations

import csv
import io
import json
import re
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bb import cards, config, units

ROOT = Path("data/kville/readings_context")
FIELDS = ("krdu_k", "krdu_1min_k", "rtma_k", "rtma_kville_gps_k", "rtma_ru_k", "rtma_ru_kville_gps_k",
          "synoptic", "wn3_surface_k", "wn3_krdu_k", "econet_durh_2m_k", "econet_durh_9m_k")
TGROUP = re.compile(r"\bT([01])(\d{3})([01])(\d{3})\b")
TEMP = re.compile(r"\s(M?\d{2})/(M?\d{2})?\s")


def settings() -> dict:
    return config.load("kville")["readings"]["context"]


def _t(s: str) -> datetime:
    return cards.parse_utc(s, "time")


def _txt(t: datetime) -> str:
    return cards.utc_text(t)


# ---- KRDU -----------------------------------------------------------------------------------------

def metar_temp_c(metar: str) -> tuple[float | None, float]:
    """(temperature °C, precision °C) from a METAR: the T group (tenths) when present, else the
    whole-degree temp/dew group."""
    m = TGROUP.search(metar)
    if m:
        v = int(m.group(2)) / 10
        return (-v if m.group(1) == "1" else v), 0.1
    m = TEMP.search(" " + metar + " ")
    if m:
        s = m.group(1)
        return (-int(s[1:]) if s.startswith("M") else int(s)), 1.0
    return None, 1.0


def parse_krdu(text: str) -> list[dict]:
    """IEM ASOS rows (data=metar, report types 1, 3, 4) -> [{valid_utc, t_k, precision_k, type}]."""
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        if not r.get("valid") or not r.get("metar"):
            continue
        c, prec = metar_temp_c(r["metar"])
        if c is None:
            continue
        t = datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        kind = "5min" if " AUTO " in r["metar"] and "MADISHF" in r["metar"] else (
            "routine" if t.minute == 51 else "special")
        out.append({"valid_utc": _txt(t), "t_k": round(units.to_si(c, "degC", "temperature"), 3),
                    "precision_k": 1.0 if kind == "5min" else prec, "type": kind})   # HF T group is whole °C
    return out


def parse_1min(text: str) -> list[dict]:
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        v, t = r.get("tmpf"), r.get("valid(UTC)")
        if not t or v in (None, "", "M"):
            continue
        out.append({"valid_utc": _txt(datetime.strptime(t, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)),
                    "t_k": round(units.f_to_k(float(v)), 3)})
    return out


def nearest(rows: list[dict], when: datetime, tol_min: float, key: str = "valid_utc") -> dict | None:
    """The row nearest `when` within tol_min; ties go to the finer precision (then the earlier)."""
    best = None
    for r in rows:
        dt = abs((_t(r[key]) - when).total_seconds())
        if dt > tol_min * 60:
            continue
        rank = (dt, r.get("precision_k", 0), r[key])
        if best is None or rank < best[0]:
            best = (rank, r)
    return best[1] if best else None


def krdu_url(start: datetime, end: datetime, cfg: dict) -> str:
    q = [("station", cfg["krdu_station"]), ("data", "metar"), ("tz", "Etc/UTC"), ("format", "onlycomma"),
         ("latlon", "no"), ("elev", "no"), ("missing", "null"), ("trace", "T"), ("direct", "no"),
         ("report_type", "1"), ("report_type", "3"), ("report_type", "4")]
    for k, t in (("1", start), ("2", end)):
        q += [(f"year{k}", t.year), (f"month{k}", t.month), (f"day{k}", t.day),
              (f"hour{k}", t.hour), (f"minute{k}", t.minute)]
    return f"{cfg['iem_asos_url']}?{urllib.parse.urlencode(q)}"


def onemin_url(start: datetime, end: datetime, cfg: dict) -> str:
    q = [("station", cfg["krdu_station"]), ("vars", "tmpf"), ("sts", start.strftime("%Y-%m-%dT%H:%MZ")),
         ("ets", end.strftime("%Y-%m-%dT%H:%MZ")), ("sample", "1min"), ("what", "download"), ("tz", "UTC")]
    return f"{cfg['iem_1min_url']}?{urllib.parse.urlencode(q)}"


# ---- RTMA / RTMA-RU ---------------------------------------------------------------------------------

def rtma_times(when: datetime, cfg: dict) -> tuple[datetime | None, datetime | None]:
    """(nearest hourly analysis within tolerance, nearest 15-minute RU analysis within tolerance)."""
    hr = (when + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
    hr = hr if abs((hr - when).total_seconds()) <= cfg["rtma_tol_min"] * 60 else None
    q = when.replace(second=0, microsecond=0)
    q = q.replace(minute=(q.minute // 15) * 15)
    ru = min((q, q + timedelta(minutes=15)), key=lambda t: abs((t - when).total_seconds()))
    ru = ru if abs((ru - when).total_seconds()) <= cfg["rtma_ru_tol_min"] * 60 else None
    return hr, ru


def rtma_url(kind: str, valid: datetime, models: dict | None = None) -> str:
    m = (models or config.load("models"))[kind]
    path = m["anl_path"].format(ymd=valid.strftime("%Y%m%d"), hh=valid.strftime("%H"), hhmm=valid.strftime("%H%M"))
    return f"{m['bucket']}/{path}"


def rtma_values(kind: str, valid: datetime, points: list[str], idx_getter, msg_getter) -> dict[str, float]:
    """{point: K} for one analysis (one ranged GET of the 2 m temperature message)."""
    from bb import grib, rtmahist
    u = rtma_url(kind, valid)
    idx = grib.parse_idx(idx_getter(u + ".idx", None).decode())
    hit = [e for e in grib.select(idx, "TMP", "2 m above ground") if e.forecast == "anl"]
    if len(hit) != 1:
        raise LookupError(f"{kind} {valid:%Y%m%d%H%M}: TMP 2 m found {len(hit)} times")
    places = [config.place(p) for p in points]
    v, vals = rtmahist.values_at(msg_getter(u, hit[0].range_header()), [(p["lat"], p["lon"]) for p in places])
    if v != valid.strftime("%Y%m%d%H%M"):
        raise ValueError(f"{kind} message valid {v}, wanted {valid:%Y%m%d%H%M}")
    return {p: round(val, 2) for p, (val, _) in zip(points, vals)}


# ---- WeatherNext ------------------------------------------------------------------------------------

def wn3_at(series_list: list, when: datetime, var: str, tol_min: float) -> dict | None:
    """The newest run (init <= when) whose native hour nearest `when` is within tol_min:
    {k, init_utc, lead_h, valid_utc}. Never interpolated."""
    best = None
    for s in series_list:
        if s is None or s.init > when or var not in s.values:
            continue
        for i, h in enumerate(s.lead_h):
            vt = s.init + timedelta(hours=int(h))
            if abs((vt - when).total_seconds()) <= tol_min * 60:
                v = float(s.values[var][i])
                if v == v and (best is None or s.init > best[0]):
                    best = (s.init, {"k": round(v, 2), "init_utc": _txt(s.init), "lead_h": int(h), "valid_utc": _txt(vt)})
    return best[1] if best else None


# ---- the fill ---------------------------------------------------------------------------------------

class Sources:
    """The network side, one method per source; tests pass recorded answers instead."""

    def __init__(self, cfg: dict | None = None):
        self.cfg = cfg or settings()
        self._wn3 = None

    def krdu(self, start: datetime, end: datetime) -> list[dict]:   # pragma: no cover - network
        from bb import obs
        return parse_krdu(obs.asos_text(krdu_url(start, end, self.cfg))[0])

    def krdu_1min(self, start: datetime, end: datetime) -> list[dict]:   # pragma: no cover - network
        from bb import grib
        return parse_1min(grib.http_get(onemin_url(start, end, self.cfg), None).decode("utf-8"))

    def rtma(self, kind: str, valid: datetime) -> dict[str, float]:   # pragma: no cover - network
        from bb import grib, rtmahist
        return rtma_values(kind, valid, self.cfg["rtma_points"], grib.http_get, rtmahist._nocache_get)

    def synoptic(self, start: datetime, end: datetime) -> list[dict]:   # pragma: no cover - network
        from bb import stations
        return stations.synoptic(config.place(self.cfg["synoptic_place"]), start=start, end=end)

    def wn3(self, place: str, kind: str) -> list:   # pragma: no cover - network (git branch read)
        from bb import wn3cache
        if self._wn3 is None:
            self._wn3 = wn3cache.load()
        return [s for k, s in sorted(self._wn3.products.items()) if k[1] == place and k[2] == kind]


def fill(reading: dict, src, have: dict | None = None) -> dict:
    """One context line for one reading: every source not yet answered is asked; a source that
    fails or has nothing near the minute leaves its field empty with a named gap."""
    cfg = src.cfg
    when = _t(reading["read_utc"])
    have = have or {}
    ctx: dict = {}
    used: dict = {}
    gaps: list[str] = []

    def need(*names):
        return any(have.get(n) is None for n in names)

    if need("krdu_k"):
        try:
            r = nearest(src.krdu(when - timedelta(minutes=15), when + timedelta(minutes=15)), when, cfg["krdu_tol_min"])
            if r:
                ctx["krdu_k"] = r["t_k"]
                used["krdu"] = {"valid_utc": r["valid_utc"], "type": r["type"], "precision_k": r["precision_k"]}
            else:
                gaps.append("krdu: no report within 10 minutes")
        except Exception as e:  # noqa: BLE001 - a source failing is a gap, never a failed run
            gaps.append(f"krdu: {type(e).__name__}: {e}"[:160])
    if need("krdu_1min_k"):
        try:
            r = nearest(src.krdu_1min(when - timedelta(minutes=2), when + timedelta(minutes=2)), when, 1)
            if r:
                ctx["krdu_1min_k"] = r["t_k"]
                used["krdu_1min"] = {"valid_utc": r["valid_utc"]}
            else:
                gaps.append("krdu 1-minute: not posted yet")
        except Exception as e:  # noqa: BLE001
            gaps.append(f"krdu 1-minute: {type(e).__name__}: {e}"[:160])
    hr, ru = rtma_times(when, cfg)
    for kind, valid, names in (("rtma", hr, ("rtma_k", "rtma_kville_gps_k")),
                               ("rtma_ru", ru, ("rtma_ru_k", "rtma_ru_kville_gps_k"))):
        if not need(*names):
            continue
        if valid is None:
            gaps.append(f"{kind}: no analysis within tolerance")
            continue
        try:
            vals = src.rtma(kind, valid)
            for n, p in zip(names, cfg["rtma_points"]):
                ctx[n] = vals.get(p)
            used[kind] = {"valid_utc": _txt(valid)}
        except Exception as e:  # noqa: BLE001
            gaps.append(f"{kind}: {type(e).__name__}: {e}"[:160])
    if need("synoptic"):
        try:
            sts = []
            for st in src.synoptic(when - timedelta(minutes=15), when + timedelta(minutes=15)):
                r = nearest([x for x in st["rows"] if x.get("t2m_k") is not None], when, cfg["synoptic_tol_min"])
                if r:
                    sts.append({"stid": st["stid"], "network": st.get("network"), "distance_mi": st.get("distance_mi"),
                                "t_k": r["t2m_k"], "valid_utc": r["valid_utc"]})
            ctx["synoptic"] = sts if sts else None
            if not sts:
                gaps.append("synoptic: no station reported within 10 minutes")
        except Exception as e:  # noqa: BLE001
            gaps.append(f"synoptic: {type(e).__name__}: {e}"[:160])
    for name, place, kind, var in (("wn3_surface_k", cfg["wn3_place"], "surface", "temperature_2m_p50"),
                                   ("wn3_krdu_k", "krdu", "station", cfg["wn3_station_var"])):
        if not need(name):
            continue
        try:
            r = wn3_at(src.wn3(place, kind), when, var, cfg["wn3_tol_min"])
            if r:
                ctx[name] = r.pop("k")
                used[name.removesuffix("_k")] = r
            else:
                gaps.append(f"{name}: no stored run covers the minute")
        except Exception as e:  # noqa: BLE001
            gaps.append(f"{name}: {type(e).__name__}: {e}"[:160])
    if need("econet_durh_2m_k"):
        gaps.append("econet: not registered (NC State CLOUDS)")
    return {"tap_id": reading["tap_id"], "read_utc": reading["read_utc"], "night": reading["night"],
            "context": ctx, "used": used, "gaps": gaps}


def read_lines(root: Path = ROOT) -> list[dict]:
    return [json.loads(t) for f in sorted(root.glob("*/*.jsonl")) for t in f.read_text().splitlines() if t.strip()]


def merged(root: Path = ROOT) -> dict[str, dict]:
    """{tap_id: {"context": {field: value}, "used": {...}, "gaps": [...latest], "final": bool}}:
    per field the newest non-empty value (lines in filled_utc order)."""
    out: dict[str, dict] = {}
    for ln in sorted(read_lines(root), key=lambda x: x.get("filled_utc", "")):
        m = out.setdefault(ln["tap_id"], {"context": {f: None for f in FIELDS}, "used": {}, "gaps": [], "final": False})
        for k, v in ln["context"].items():
            if v is not None:
                m["context"][k] = v
        m["used"].update(ln.get("used", {}))
        m["gaps"] = ln.get("gaps", [])
        m["final"] = m["final"] or ln.get("final", False)
    return out


def missing(ctx: dict) -> list[str]:
    """Fields still worth asking for (ECONet is skipped until registered)."""
    return [f for f in FIELDS if ctx.get(f) is None and not f.startswith("econet")]


def run(run_id: str, readings: list[dict], src, now: datetime, root: Path = ROOT) -> dict:
    """Fill every reading that still misses a field and is younger than final_after_h. Readings
    less than wait_min old wait (RTMA and the KRDU archive post a few minutes late)."""
    cfg = src.cfg
    have = merged(root)
    lines, skipped = [], 0
    for r in sorted(readings, key=lambda x: x["read_utc"]):
        m = have.get(r["tap_id"])
        if m and (m["final"] or not missing(m["context"])):
            continue
        age_h = (now - _t(r["read_utc"])).total_seconds() / 3600
        if age_h * 60 < cfg["wait_min"]:
            skipped += 1
            continue
        ln = fill(r, src, (m or {}).get("context"))
        ln["filled_utc"] = _txt(now)
        ln["run_id"] = run_id
        ctx = {**((m or {}).get("context") or {}), **{k: v for k, v in ln["context"].items() if v is not None}}
        ln["final"] = not missing(ctx) or age_h >= cfg["final_after_h"]
        lines.append(ln)
    by_night: dict[str, list] = {}
    for ln in lines:
        by_night.setdefault(ln["night"], []).append(ln)
    files = []
    for night, ls in sorted(by_night.items()):
        f = root / night / f"{run_id}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a") as fh:
            for ln in ls:
                fh.write(json.dumps(ln, sort_keys=True) + "\n")
        files.append(str(f))
    return {"filled": len(lines), "waiting": skipped, "files": files,
            "gaps": sorted({g.split(":")[0] for ln in lines for g in ln["gaps"]})}


def display_rule_check(readings: list[dict], ctx: dict[str, dict]) -> dict:
    """Section 19 threshold rule ("the app reading 31 or lower" = T < 31.5 °F)"""
    line = units.f_to_k(31.5)
    rows = []
    for r in readings:
        c = (ctx.get(r["tap_id"]) or {}).get("context") or {}
        for ref in ("krdu_k", "rtma_ru_k", "krdu_1min_k"):
            v = c.get(ref)
            if v is None:
                continue
            f = (v - 273.15) * 9 / 5 + 32
            rows.append({"tap_id": r["tap_id"], "ref": ref, "ref_f": round(f, 1), "app_f": r["app_f"],
                         "near_line": abs(f - 31.5) <= 2, "same_side": (r["app_f"] <= 31) == (v < line)})
    near = [x for x in rows if x["near_line"]]
    return {"n": len(rows), "near_line": len(near), "near_line_other_side": [x for x in near if not x["same_side"]],
            "rows": rows}


def main(argv: list[str] | None = None) -> int:
    import argparse
    from bb import readings
    ap = argparse.ArgumentParser(prog="python -m bb.readings context")
    ap.add_argument("--run", required=True)
    ap.add_argument("--now", default=None)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--readings-root", type=Path, default=readings.ROOT)
    a = ap.parse_args(argv)
    now = cards.parse_utc(a.now, "--now") if a.now else datetime.now(timezone.utc)
    res = run(a.run, readings.read_all(a.readings_root), Sources(), now, a.root)
    print(json.dumps(res, indent=1))
    return 0
