"""    bb wn3 point <place> [--case C] [--what station|surface] [--step H]
    bb wn3 trend --event ID [--case C] [--runs N]

point: the newest stored run at a fetched place. `station` = station-head 2 m temperature
p10/p50/p90 for each stored hour (the night window, native 1-hour axis); `surface` = the 0.1°
cloud, wind, rain and pressure percentiles every --step hours (sub-sampled native hours, never
interpolated). trend: WN3's probability for a case event over its recorded runs, with the same
shape labels as `bb trend`. At launch WN3 is a percentile summary, not members: no crossing times.

Exit 0: shown. Exit 1: nothing stored for that place or event (a gap). Exit 2: bad arguments.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from bb import btfit, cards, config, output, runmeta, trend, units

SOURCE = "WeatherNext 3 summary via wn3-cache (Google DeepMind; experimental, not official warnings)"

SURFACE_COLS = [("total_cloud_cover", "fraction", "cloud"), ("low_cloud_cover", "fraction", "low cloud"),
                ("wind_speed_10m", "speed", "wind 10m"), ("wind_speed_100m", "speed", "wind 100m"),
                ("total_precipitation_1hr", "length", "rain 1h"), ("temperature_2m", "temperature", "temp 2m")]


def _num(x) -> float | None:
    return None if x is None or not np.isfinite(x) else float(x)


def point_data(cache, place: str, what: str, step: int) -> tuple[dict, list[str], datetime | None]:
    cfg = config.load("wn3")
    if place not in cfg["fetch"]["places"]:
        return {"place": place}, [f"WN3 is fetched only for {', '.join(cfg['fetch']['places'])}"], None
    s = cache.newest(place, what)
    if s is None:
        return {"place": place}, [f"no WN3 {what} product stored for {place} yet"], None
    tz = ZoneInfo(config.place(place)["tz"])
    keys = ([f"{v}_{st}" for v in cfg["variables"]["station"] for st in ("p10", "p50", "p90")]
            if what == "station" else [f"{v}_{st}" for v, _, _ in SURFACE_COLS for st in ("p10", "p50", "p90")])
    keys = [k for k in keys if k in s.values]
    idx = list(range(len(s.lead_h))) if what == "station" else list(range(0, len(s.lead_h), step))
    rows = [{"valid_utc": cards.utc_text(s.init + timedelta(hours=int(s.lead_h[i]))),
             "lead_h": int(s.lead_h[i]), **{k: _num(s.values[k][i]) for k in keys}} for i in idx]
    data = {"place": place, "what": what, "init_utc": cards.utc_text(s.init), "tz": str(tz),
            "step_h": 1 if what == "station" else step, "native_step_h": 1, "rows": rows,
            "attribution": cfg["attribution"], "terms_url": cfg["terms_url"]}
    return data, [], s.init


def point_lines(d: dict) -> list[str]:
    if not d.get("rows"):
        return []
    tz = ZoneInfo(d["tz"])
    loc = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(tz).strftime("%a %H:%M")
    if d["what"] == "station":
        v = "station_head_temperature_2m"
        head = [f"WN3 {d['init_utc'][11:13]}Z station-head 2 m temperature at {d['place']} (p10 / p50 / p90)"]
        rows = [[loc(r["valid_utc"]), f"+{r['lead_h']}h"] + [units.render(r.get(f"{v}_{st}"), "temperature")
                                                            for st in ("p10", "p50", "p90")] for r in d["rows"]]
        body = output.table(["local", "lead", "p10", "p50", "p90"], rows)
    else:
        head = [f"WN3 {d['init_utc'][11:13]}Z 0.1° surface at {d['place']}, p50 (p10-p90), every {d['step_h']} h"]
        rows = []
        for r in d["rows"]:
            cells = [loc(r["valid_utc"]), f"+{r['lead_h']}h"]
            for var, kind, _ in SURFACE_COLS:
                mid = r.get(f"{var}_p50")
                lo, hi = r.get(f"{var}_p10"), r.get(f"{var}_p90")
                cells.append("—" if mid is None else
                             f"{units.render(mid, kind)} ({units.render(lo, kind)}-{units.render(hi, kind)})")
            rows.append(cells)
        body = output.table(["local", "lead"] + [lab for _, _, lab in SURFACE_COLS], rows)
    return head + body + [d["attribution"]]


def trend_data(case_id: str, event_id: str, runs: int, now: datetime) -> tuple[dict, list[str]]:
    data, gaps = trend.trend(case_id, event_id, runs, "probability", now)
    data["systems"] = {k: v for k, v in data["systems"].items() if k == "wn3"}
    if not data["systems"]:
        gaps = [f"no WN3 record yet for {event_id} (WN3 records events at its fetch places only)"]
    data["attribution"] = config.load("wn3")["attribution"]
    return data, gaps


def _case(a) -> str | None:
    return a.case or os.environ.get("BLUEBIRD_CASE")


def main_point(argv) -> int:
    ap = argparse.ArgumentParser(prog="bb wn3 point")
    ap.add_argument("place")
    ap.add_argument("--case")
    ap.add_argument("--what", choices=["station", "surface"], default="station")
    ap.add_argument("--step", type=int, default=3, help="hours between surface rows (native 1)")
    a = ap.parse_args(argv)
    case = _case(a)
    if not case or not 1 <= a.step <= 24:
        print("bb wn3 point: name --case (or set BLUEBIRD_CASE); --step 1 to 24", file=sys.stderr)
        return 2
    if btfit.wn3_purged():
        print("bb wn3 point: WeatherNext data was purged", file=sys.stderr)
        return 1
    try:
        from bb import wn3cache
        cache = wn3cache.load()
    except (OSError, RuntimeError, ValueError) as e:
        print(f"bb wn3 point: wn3-cache unreadable: {str(e)[:120]}", file=sys.stderr)
        return 1
    now = datetime.now(timezone.utc)
    data, gaps, init = point_data(cache, a.place, a.what, a.step)
    rec = output.Record("bb wn3 point", SOURCE, now, data, runmeta.current(), model_run_utc=init,
                        native_step_h=1, gaps=gaps)
    try:
        _, text = output.emit(rec, case, point_lines(data))
    except output.OutputError as e:
        print(f"bb wn3 point: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 1 if gaps else 0


def main_trend(argv) -> int:
    ap = argparse.ArgumentParser(prog="bb wn3 trend")
    ap.add_argument("--event", required=True)
    ap.add_argument("--case")
    ap.add_argument("--runs", type=int, default=int(config.load("trend")["default_runs"]))
    a = ap.parse_args(argv)
    case = _case(a)
    if not case or not 1 <= a.runs <= 24:
        print("bb wn3 trend: name --case (or set BLUEBIRD_CASE); --runs 1 to 24", file=sys.stderr)
        return 2
    now = datetime.now(timezone.utc)
    try:
        data, gaps = trend_data(case, a.event, a.runs, now)
        data["checked_utc"] = cards.utc_text(now)
        rec = output.Record("bb wn3 trend", "committed guidance history (ledger/guidance), system wn3", now,
                            data, runmeta.current(), gaps=gaps)
        lines = trend.lines_for(data) + ([data["attribution"]] if data["systems"] else [])
        _, text = output.emit(rec, case, lines)
    except (ValueError, OSError, output.OutputError) as e:
        print(f"bb wn3 trend: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 1 if gaps else 0


# ----- cloud, wind, compare (segment 7) ---------------------------------------------------------
def _first(vals, test, start: int = 0) -> int | None:
    for i in range(start, len(vals)):
        v = vals[i]
        if v is not None and np.isfinite(v) and test(v):
            return i
    return None


def cloud_data(cache, place: str) -> tuple[dict, list[str], datetime | None]:
    """When total and low cloud first reach `cloud_cloudy` (arrival) and then first fall to
    `cloud_clear` (clearing), on p50, with p90 (earliest arrival / latest clearing) and p10 (latest
    arrival / earliest clearing) beside it. Native hours only; None = not within window_h."""
    d, gaps, s, sc = _surface(cache, place)
    if s is None:
        return d, gaps, None
    hours = [int(h) for h in s.lead_h][: int(sc["window_h"])]
    out = {}
    for var in ("total_cloud_cover", "low_cloud_cover"):
        res = {}
        for st in ("p10", "p50", "p90"):
            v = [float(x) for x in s.values[f"{var}_{st}"][: len(hours)]]
            arr = _first(v, lambda x: x >= float(sc["cloud_cloudy"]))
            clr = _first(v, lambda x: x <= float(sc["cloud_clear"]), arr or 0) if arr is not None else \
                _first(v, lambda x: x <= float(sc["cloud_clear"]))
            res[st] = {"arrives_utc": _vt(s, hours, arr), "clears_utc": _vt(s, hours, clr),
                       "start": round(v[0], 3) if v else None}
        out[var] = res
    d.update({"cloud": out, "cloudy_at": sc["cloud_cloudy"], "clear_at": sc["cloud_clear"],
              "window_h": len(hours)})
    return d, gaps, s.init


def wind_data(cache, place: str) -> tuple[dict, list[str], datetime | None]:
    """The first native hour from which 10 m wind p50 stays at or below calm_wind_ms for calm_hours
    (decoupling), with the 10 m / 100 m ratio at that hour (low = decoupled), and the same on p90
    (the windier side: latest likely drop-off)."""
    d, gaps, s, sc = _surface(cache, place)
    if s is None:
        return d, gaps, None
    hours = [int(h) for h in s.lead_h][: int(sc["window_h"])]
    calm, need = float(sc["calm_wind_ms"]), int(sc["calm_hours"])
    res = {}
    for st in ("p50", "p90"):
        v10 = [float(x) for x in s.values[f"wind_speed_10m_{st}"][: len(hours)]]
        v100 = [float(x) for x in s.values[f"wind_speed_100m_{st}"][: len(hours)]]
        at = next((i for i in range(len(v10) - need + 1)
                   if all(np.isfinite(x) and x <= calm for x in v10[i:i + need])), None)
        res[st] = {"drops_utc": _vt(s, hours, at),
                   "ratio_10_100": None if at is None or not v100[at] else round(v10[at] / v100[at], 2),
                   "min_10m_ms": round(float(np.nanmin(v10)), 2) if v10 else None}
    d.update({"wind": res, "calm_wind_ms": calm, "calm_hours": need, "window_h": len(hours)})
    return d, gaps, s.init


def precip_data(cache, place: str) -> tuple[dict, list[str], datetime | None]:
    """Onset, end and a rough total of 1-hour precipitation from the hourly percentiles (level 4.4b;
    Product Document section 10 `bb wn3 precip`). Onset = the first native hour whose percentile
    reaches `wet_m_per_h`; end = the last wet hour of that first wet spell. p90 gives the earliest
    likely onset and the wettest side, p10 the driest. The total is the sum of hourly p50s over the
    window: a central figure, not the median of the total (percentiles don't add). An hour above
    `unevaluated_m_per_6h / 6` is flagged: Google evaluated nothing beyond about 4 mm per 6 hours."""
    d, gaps, s, sc = _surface(cache, place)
    if s is None:
        return d, gaps, None
    key = "total_precipitation_1hr"
    if f"{key}_p50" not in s.values:
        return d, [f"no WN3 hourly precipitation in the stored {place} product"], s.init
    hours = [int(h) for h in s.lead_h][: int(sc["window_h"])]
    wet = float(sc["wet_m_per_h"])
    res = {}
    for st in ("p10", "p50", "p90"):
        v = [float(x) for x in s.values[f"{key}_{st}"][: len(hours)]]
        on = _first(v, lambda x: x >= wet)
        end = None
        if on is not None:
            dry = _first(v, lambda x: x < wet, on)
            end = (dry - 1) if dry is not None else len(v) - 1
        res[st] = {"onset_utc": _vt(s, hours, on), "end_utc": _vt(s, hours, end),
                   "wet_hours": sum(1 for x in v if np.isfinite(x) and x >= wet),
                   "max_hour_m": round(float(np.nanmax(v)), 6) if v else None}
    p50 = [float(x) for x in s.values[f"{key}_p50"][: len(hours)]]
    hi = [float(x) for x in s.values[f"{key}_p90"][: len(hours)]]
    hi = [x if np.isfinite(x) else 0.0 for x in hi]
    six = max((sum(hi[i:i + 6]) for i in range(max(1, len(hi) - 5))), default=0.0)
    d.update({"precip": res, "sum_p50_m": round(float(np.nansum(p50)), 6), "wet_m_per_h": wet,
              "unevaluated": six > float(sc["unevaluated_m_per_6h"]), "window_h": len(hours)})
    return d, gaps, s.init


def precip_lines(d: dict) -> list[str]:
    if "precip" not in d:
        return []
    p = d["precip"]
    out = [f"WN3 {d['init_utc'][11:13]}Z hourly precipitation at {d['place']} (from percentiles; not member paths)",
           f"wet = {units.render(d['wet_m_per_h'], 'length')} or more in an hour, next {d['window_h']} h"]
    rows = [[st, _loc(p[st]["onset_utc"], d["tz"]), _loc(p[st]["end_utc"], d["tz"]), str(p[st]["wet_hours"]),
             units.render(p[st]["max_hour_m"], "length")] for st in ("p90", "p50", "p10")]
    out += output.table(["side", "starts", "first spell ends", "wet hours", "wettest hour"], rows)
    out.append(f"sum of hourly medians: {units.render(d['sum_p50_m'], 'length')} (a central figure; percentiles don't add)")
    if d["unevaluated"]:
        out.append("an hour on the wet side is beyond what Google evaluated (about 4 mm per 6 hours): unevaluated range")
    return out + [d["attribution"]]


def runs_data(cache, now: datetime) -> tuple[dict, list[str]]:
    """Cycles stored in the cache, when each was first seen, and lateness against Google's target
    arrival (Product Document section 10 `bb wn3 runs`; level 4.4b). The member layer is off (no billing)."""
    cfg = config.load("wn3")
    cyc = cfg["cycles"]
    rows = []
    inits = sorted({datetime.strptime(k[0], "%Y%m%dT%HZ").replace(tzinfo=timezone.utc) for k in cache.products})
    for init in inits[-int(cfg["seat"]["runs_show"]):]:
        main = init.hour in cyc["main_hours_utc"]
        target = init + timedelta(seconds=int(cyc["arrival_after_init_s"]["main" if main else "interim"]))
        seen = (cache.arrivals.get(int(init.timestamp())) or [0, 0])[0]
        seen_t = datetime.fromtimestamp(seen, tz=timezone.utc) if seen else None
        late_s = None if seen_t is None else int((seen_t - target).total_seconds())
        places = sorted({k[1] for k in cache.products if k[0] == init.strftime("%Y%m%dT%HZ")})
        rows.append({"init_utc": cards.utc_text(init), "kind": "main" if main else "interim",
                     "target_utc": cards.utc_text(target), "seen_utc": cards.utc_text(seen_t) if seen_t else None,
                     "late_s": late_s, "late": late_s is not None and late_s > int(cyc["late_after_s"]),
                     "places": places})
    gaps = [] if rows else ["no WN3 cycle stored in the cache"]
    newest = inits[-1] if inits else None
    return {"rows": rows, "member_layer": _member_layer_on(),
            "newest_init_utc": cards.utc_text(newest) if newest else None,
            "newest_age_s": int((now - newest).total_seconds()) if newest else None,
            "status": cache.status_line(now), "attribution": cfg["attribution"]}, gaps


def _member_layer_on() -> bool:
    """The switch lives in the protected seat policy (ops/policy/seats.json wn3_member_layer)."""
    import json
    try:
        return json.loads((config.ROOT / "ops" / "policy" / "seats.json").read_text()).get("wn3_member_layer") is True
    except (OSError, ValueError):
        return False


def runs_lines(d: dict) -> list[str]:
    out = [f"WN3 cycles stored ({d['status']}); member layer {'on' if d['member_layer'] else 'off (summary layer, free)'}"]
    rows = []
    for r in d["rows"]:
        late = "—" if r["late_s"] is None else ("late" if r["late"] else "on time")
        rows.append([r["init_utc"][5:13].replace("T", " ") + "Z", r["kind"],
                     "not logged" if r["seen_utc"] is None else r["seen_utc"][5:16].replace("T", " ") + "Z",
                     late, ",".join(r["places"])])
    out += output.table(["init", "cycle", "first seen", "arrival", "places"], rows)
    return out + ([d["attribution"]] if d["rows"] else [])


def main_runs(argv) -> int:
    ap = argparse.ArgumentParser(prog="bb wn3 runs")
    ap.add_argument("--case")
    a = ap.parse_args(argv)
    case = _case(a) or "scratch"
    if btfit.wn3_purged():
        print("bb wn3 runs: WeatherNext data was purged", file=sys.stderr)
        return 1
    try:
        from bb import wn3cache
        cache = wn3cache.load()
    except (OSError, RuntimeError, ValueError) as e:
        print(f"bb wn3 runs: wn3-cache unreadable: {str(e)[:120]}", file=sys.stderr)
        return 1
    now = datetime.now(timezone.utc)
    data, gaps = runs_data(cache, now)
    rec = output.Record("bb wn3 runs", SOURCE, now, data, runmeta.current(), native_step_h=1, gaps=gaps)
    try:
        _, text = output.emit(rec, case, runs_lines(data))
    except output.OutputError as e:
        print(f"bb wn3 runs: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 1 if gaps or any(r["late"] for r in data["rows"][-1:]) else 0


def _surface(cache, place: str):
    cfg = config.load("wn3")
    d = {"place": place, "attribution": cfg["attribution"], "terms_url": cfg["terms_url"]}
    if place not in cfg["fetch"]["places"]:
        return d, [f"WN3 is fetched only for {', '.join(cfg['fetch']['places'])}"], None, None
    s = cache.newest(place, "surface")
    if s is None:
        return d, [f"no WN3 surface product stored for {place} yet"], None, None
    d.update({"init_utc": cards.utc_text(s.init), "tz": config.place(place)["tz"], "native_step_h": 1})
    return d, [], s, cfg["seat"]


def _vt(s, hours: list[int], i: int | None) -> str | None:
    return None if i is None else cards.utc_text(s.init + timedelta(hours=hours[i]))


def _loc(t: str | None, tz: str) -> str:
    if t is None:
        return "not within window"
    return datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(ZoneInfo(tz)).strftime("%a %H:%M")


def cloud_lines(d: dict) -> list[str]:
    if "cloud" not in d:
        return []
    out = [f"WN3 {d['init_utc'][11:13]}Z cloud timing at {d['place']} (from percentiles; not a crossing time)",
           f"cloudy = {units.render(d['cloudy_at'], 'fraction')} or more, clear = {units.render(d['clear_at'], 'fraction')} "
           f"or less, next {d['window_h']} h"]
    rows = []
    for var, lab in (("total_cloud_cover", "total"), ("low_cloud_cover", "low")):
        c = d["cloud"][var]
        rows.append([lab, units.render(c["p50"]["start"], "fraction"), _loc(c["p50"]["arrives_utc"], d["tz"]),
                     _loc(c["p90"]["arrives_utc"], d["tz"]), _loc(c["p50"]["clears_utc"], d["tz"]),
                     _loc(c["p10"]["clears_utc"], d["tz"])])
    out += output.table(["cloud", "now p50", "arrives p50", "earliest (p90)", "clears p50", "earliest (p10)"], rows)
    return out + [d["attribution"]]


def wind_lines(d: dict) -> list[str]:
    if "wind" not in d:
        return []
    w = d["wind"]
    out = [f"WN3 {d['init_utc'][11:13]}Z wind drop-off at {d['place']} (from percentiles; not a crossing time)",
           f"calm = 10 m wind {units.render(d['calm_wind_ms'], 'speed')} or less for {d['calm_hours']} h, "
           f"next {d['window_h']} h"]
    rows = [[st, _loc(w[st]["drops_utc"], d["tz"]), "—" if w[st]["ratio_10_100"] is None else f"{w[st]['ratio_10_100']:.2f}",
             units.render(w[st]["min_10m_ms"], "speed")] for st in ("p50", "p90")]
    out += output.table(["10 m wind", "calm from", "10m/100m then", "lowest"], rows)
    return out + [d["attribution"]]


def compare_data(case_id: str, event_id: str, now: datetime) -> tuple[dict, list[str]]:
    """Each system's newest recorded probability for the event (guidance history), WN3 beside
    them, and WN3 minus the baseline. WN3 starts from ECMWF's analysis: one family with ECMWF."""
    data, _ = trend.trend(case_id, event_id, 1, "probability", now)
    want = config.load("wn3")["seat"]["compare_systems"]
    latest = {s: v["runs"][-1] for s, v in data["systems"].items() if s in want and v["runs"]}
    rows = [{"system": s, "p": latest[s]["value"], "cycle_utc": latest[s]["cycle_utc"]} for s in want if s in latest]
    gaps = []
    if "wn3" not in latest:
        gaps.append(f"no WN3 record yet for {event_id}")
    if "baseline" not in latest:
        gaps.append(f"no baseline record yet for {event_id}")
    diff = round(latest["wn3"]["value"] - latest["baseline"]["value"], 4) if not gaps else None
    return {"case": case_id, "event": event_id, "kind": data["kind"], "rows": rows, "wn3_minus_baseline": diff,
            "attribution": config.load("wn3")["attribution"]}, gaps


def compare_lines(d: dict) -> list[str]:
    out = [f"WN3 against the other systems for {d['event']} ({d['kind']}), newest run each"]
    out += output.table(["system", "chance", "run"], [[r["system"], f"{round(100 * r['p'])}%",
                                                       r["cycle_utc"][5:13].replace("T", " ") + "Z"] for r in d["rows"]])
    if d["wn3_minus_baseline"] is not None:
        out.append(f"WN3 minus baseline: {round(100 * d['wn3_minus_baseline']):+d} points "
                   "(WN3 counts inside the ECMWF family: agreement with ecmwf is one view)")
    return out + ([d["attribution"]] if d["rows"] else [])


def _surface_cmd(name: str, fn, lines_fn, argv) -> int:
    ap = argparse.ArgumentParser(prog=f"bb wn3 {name}")
    ap.add_argument("place")
    ap.add_argument("--case")
    a = ap.parse_args(argv)
    case = _case(a)
    if not case:
        print(f"bb wn3 {name}: name --case (or set BLUEBIRD_CASE)", file=sys.stderr)
        return 2
    if btfit.wn3_purged():
        print(f"bb wn3 {name}: WeatherNext data was purged", file=sys.stderr)
        return 1
    try:
        from bb import wn3cache
        cache = wn3cache.load()
    except (OSError, RuntimeError, ValueError) as e:
        print(f"bb wn3 {name}: wn3-cache unreadable: {str(e)[:120]}", file=sys.stderr)
        return 1
    now = datetime.now(timezone.utc)
    data, gaps, init = fn(cache, a.place)
    rec = output.Record(f"bb wn3 {name}", SOURCE, now, data, runmeta.current(), model_run_utc=init,
                        native_step_h=1, gaps=gaps)
    try:
        _, text = output.emit(rec, case, lines_fn(data))
    except output.OutputError as e:
        print(f"bb wn3 {name}: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 1 if gaps else 0


def main_cloud(argv) -> int:
    return _surface_cmd("cloud", cloud_data, cloud_lines, argv)


def main_wind(argv) -> int:
    return _surface_cmd("wind", wind_data, wind_lines, argv)


def main_precip(argv) -> int:
    return _surface_cmd("precip", precip_data, precip_lines, argv)


def main_compare(argv) -> int:
    ap = argparse.ArgumentParser(prog="bb wn3 compare")
    ap.add_argument("place", nargs="?", help="ignored: the event names its place")
    ap.add_argument("--event", required=True)
    ap.add_argument("--case")
    a = ap.parse_args(argv)
    case = _case(a)
    if not case:
        print("bb wn3 compare: name --case (or set BLUEBIRD_CASE)", file=sys.stderr)
        return 2
    now = datetime.now(timezone.utc)
    try:
        data, gaps = compare_data(case, a.event, now)
        rec = output.Record("bb wn3 compare", "committed guidance history (ledger/guidance)", now, data,
                            runmeta.current(), gaps=gaps)
        _, text = output.emit(rec, case, compare_lines(data))
    except (ValueError, OSError, output.OutputError) as e:
        print(f"bb wn3 compare: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 1 if gaps else 0



Z90 = 1.2815515655446004      # p90 - p10 = 2 * Z90 * sigma for a normal


def _phi(x: float) -> float:
    import math
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def cross_data(cache, place: str, threshold_k: float, by_local: list[str], start_utc: datetime
               ) -> tuple[dict, list[str], datetime | None]:
    """For each window point (the first local clock time `by` after `start_utc`), the MAXIMUM hourly
    P(station-head 2 m temperature below the threshold) between the start and that point, from a normal
    fitted to each native hour's p10/p50/p90. Not a first-crossing time: hours are not independent and
    no member path is seen (that needs the member layer)."""
    d, gaps, init = point_data(cache, place, "station", 1)
    if gaps:
        return d, gaps, init
    v = "station_head_temperature_2m"
    tz = ZoneInfo(d["tz"])
    hours = []
    for r in d["rows"]:
        t = datetime.fromisoformat(r["valid_utc"].replace("Z", "+00:00"))
        lo, mid, hi = r.get(f"{v}_p10"), r.get(f"{v}_p50"), r.get(f"{v}_p90")
        if None in (lo, mid, hi):
            continue
        sigma = max((hi - lo) / (2 * Z90), 0.1)
        hours.append((t, _phi((threshold_k - mid) / sigma)))
    points, gaps = [], []
    for b in by_local:
        hh, mm = (int(x) for x in b.split(":"))
        loc = start_utc.astimezone(tz)
        t = loc.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if t <= loc:
            t += timedelta(days=1)
        inside = [(ht, p) for ht, p in hours if start_utc <= ht <= t]
        if not inside or max(ht for ht, _ in inside) < t - timedelta(hours=1):
            gaps.append(f"WN3 run does not reach {b} local")
            continue
        ht, p = max(inside, key=lambda x: x[1])
        points.append({"by_local": b, "by_utc": cards.utc_text(t), "p_max_hour": round(p, 4),
                       "max_hour_utc": cards.utc_text(ht), "hours": len(inside)})
    data = {"place": place, "init_utc": d["init_utc"], "tz": d["tz"], "threshold_k": threshold_k,
            "start_utc": cards.utc_text(start_utc), "points": points,
            "label": "not a true first crossing: the highest single-hour chance, from a normal fitted to each "
                     "hour's percentiles", "attribution": d["attribution"]}
    return data, gaps, init


def cross_lines(d: dict) -> list[str]:
    if not d.get("points"):
        return []
    tz = ZoneInfo(d["tz"])
    loc = lambda t: datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(tz).strftime("%a %H:%M")
    head = [f"WN3 {d['init_utc'][11:13]}Z at {d['place']}: highest hourly chance below "
            f"{units.render(d['threshold_k'], 'temperature')} from {loc(d['start_utc'])} ({d['label']})"]
    rows = [[loc(pt["by_utc"]), f"{round(100 * pt['p_max_hour'])}%", loc(pt["max_hour_utc"])] for pt in d["points"]]
    return head + output.table(["by", "max hourly P", "at"], rows) + [d["attribution"]]


def main_cross(argv) -> int:
    ap = argparse.ArgumentParser(prog="bb wn3 cross")
    ap.add_argument("place")
    ap.add_argument("--case")
    ap.add_argument("--threshold", type=float, required=True, help="°F")
    ap.add_argument("--by", default="00:00,02:00", help="local clock times, comma separated")
    ap.add_argument("--window-start", default=None, help="UTC ISO time (default: now)")
    a = ap.parse_args(argv)
    case = _case(a)
    try:
        by = [b.strip() for b in a.by.split(",") if b.strip()]
        for b in by:
            hh, mm = (int(x) for x in b.split(":"))
            assert 0 <= hh < 24 and 0 <= mm < 60
        now = datetime.now(timezone.utc)
        start = datetime.fromisoformat(a.window_start.replace("Z", "+00:00")) if a.window_start else now
    except (ValueError, AssertionError):
        print("bb wn3 cross: --by HH:MM[,HH:MM]; --window-start an ISO UTC time", file=sys.stderr)
        return 2
    if not case or not -60 <= a.threshold <= 120:
        print("bb wn3 cross: name --case (or set BLUEBIRD_CASE); --threshold in °F", file=sys.stderr)
        return 2
    if btfit.wn3_purged():
        print("bb wn3 cross: WeatherNext data was purged", file=sys.stderr)
        return 1
    try:
        from bb import wn3cache
        cache = wn3cache.load()
    except (OSError, RuntimeError, ValueError) as e:
        print(f"bb wn3 cross: wn3-cache unreadable: {str(e)[:120]}", file=sys.stderr)
        return 1
    thr_k = (a.threshold - 32.0) * 5.0 / 9.0 + 273.15
    data, gaps, init = cross_data(cache, a.place, thr_k, by, start)
    rec = output.Record("bb wn3 cross", SOURCE, now, data, runmeta.current(), model_run_utc=init,
                        native_step_h=1, gaps=gaps)
    try:
        _, text = output.emit(rec, case, cross_lines(data))
    except output.OutputError as e:
        print(f"bb wn3 cross: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return 1 if gaps else 0
