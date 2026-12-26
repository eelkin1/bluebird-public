"""The `bb` command line (Product Document section 10).

Every command saves its full result with `bb.output` (cases/<case>/data/<ref>.json) and
prints a compact stamped table. No command takes a URL, host or path: places, cycles and
case ids are names checked against config and fixed patterns. The case comes from `--case`
or BLUEBIRD_CASE (default `scratch`)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from bb import analysis, casewindow, backtest, btfit, btscore, baserate, climo, history_check, proxy, rtmahist, config, ens, grib, net, nbm, obs, output, point, runmeta, stations, units, vtec

CYCLE = re.compile(r"^\d{8}T\d{2}Z$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _case(args) -> str:
    return args.case or os.environ.get("BLUEBIRD_CASE") or "scratch"


def _place(key: str, case: str | None = None) -> dict:
    """"""
    from bb import anyplace
    try:
        return anyplace.resolve(key, case)
    except anyplace.PlaceError as e:
        raise SystemExit(f"bb: {e}") from None


def _place_window(args, temperature_only: bool = False):
    """--place (default"""
    case = _case(args)
    args.place = args.place or casewindow.default_place(case) or "kville"
    place = _place(args.place, case)
    args.place = place["key"]                 # downstream tools take the resolved key (LAT,LON for a point)
    return place, casewindow.window(case, args.place, place, temperature_only)


LAST: dict = {}


def _finish(args, rec: output.Record, lines: list[str]) -> int:
    rec.gaps = sorted(set(rec.gaps) | set(net.default().gaps))
    ref, text = output.emit(rec, _case(args), lines)
    LAST.update(ref=ref, gaps=list(rec.gaps), command=rec.command)
    sys.stdout.write(text)
    return 0


def _short(t: str) -> str:
    return t[5:16].replace("T", " ")


def _win_data(win) -> dict:
    if win is None:
        return {"kind": "coming_night"}
    return {"kind": "case", "events": list(win.events), "start_utc": ens.utc_text(win.start),
            "end_utc": ens.utc_text(win.end)}


# ----- bb show --------------------------------------------------------------------------
def cmd_show(args) -> int:
    rec = output.load(_case(args), args.ref)
    node = rec
    for part in (args.path.split(".") if args.path else []):
        if isinstance(node, list):
            if not part.lstrip("-").isdigit():
                raise SystemExit(f"bb show: {part!r} is not a list index")
            node = node[int(part)]
        elif isinstance(node, dict):
            if part not in node:
                raise SystemExit(f"bb show: no key {part!r}; keys: {', '.join(sorted(node))[:300]}")
            node = node[part]
        else:
            raise SystemExit(f"bb show: {part!r} goes below a value")
    head = f"bb show {args.ref}{'.' + args.path if args.path else ''} · {rec['source']} · got {rec['retrieved_utc']}"
    if isinstance(node, list) and node and isinstance(node[0], dict):
        keys = list(node[0])
        body = output.table(keys, [[r.get(k) for k in keys] for r in node])
    elif isinstance(node, (dict, list)):
        body = json.dumps(node, indent=1, sort_keys=True).splitlines()
    else:
        body = [json.dumps(node)]
    lines = [head] + body
    text = "\n".join(lines[:output.MAX_LINES - 1])
    if len(lines) > output.MAX_LINES - 1:
        text += f"\n… {len(lines) - output.MAX_LINES + 1} more lines: narrow with --path"
    sys.stdout.write(text.encode()[:output.MAX_BYTES - 1].decode("utf-8", "ignore") + "\n")
    return 0


# ----- bb obs ---------------------------------------------------------------------------
def latest_analysis(kind: str, place: dict, now: datetime, back_h: int = 4, getter=None) -> dict | None:
    base = now.replace(minute=0, second=0, microsecond=0)
    kw = {"getter": getter} if getter else {}
    for h in range(0, back_h + 1):
        valid = base - timedelta(hours=h)
        try:
            return analysis.point(kind, valid, place["lat"], place["lon"], **kw)
        except (net.Throttled, net.BudgetSpent):
            raise
        except (OSError, LookupError):
            continue
    return None


def cmd_obs(args, now: datetime | None = None) -> int:
    now = now or _now()
    case = _case(args)
    own = casewindow.default_place(case)      # a framed place with no preset entry: observe there by default
    if args.place is None:
        args.place = own if own and own not in config.load("places")["places"] else "krdu"
    if args.at is None:
        args.at = own if own and own not in config.load("places")["places"] else "kville"
    args.place = _place(args.place, case)["key"]
    args.at = _place(args.at, case)["key"]
    start = now - timedelta(hours=args.hours)
    gaps: list[str] = []
    data: dict = {"asos": None, "analysis": None}
    try:
        data["asos"] = obs.asos(args.place, start, now, backup=True)
        if data["asos"].get("source", obs.IEM) != obs.IEM:
            gaps.append(f"nothing from Iowa State: these airport reports are from {data['asos']['source']}")
    except (net.Throttled, net.BudgetSpent, LookupError) as exc:
        gaps.append(f"asos: {exc}")
    if args.analysis != "none":
        at = _place(args.at, case)
        try:
            a = latest_analysis(args.analysis, at, now)
            data["analysis"] = a and {**a, "place": args.at, "t2m_k": a["t2m_k"], "td2m_k": a["td2m_k"]}
            if a is None:
                gaps.append(f"{args.analysis}: no analysis in the last 4 hours")
        except (net.Throttled, net.BudgetSpent) as exc:
            gaps.append(f"{args.analysis}: {exc}")
    raw: dict = {}
    if args.stations:
        at = _place(args.at, case)
        try:
            data["nearby"] = stations.nearby(at, now=now)
            if not data["nearby"]:
                gaps.append("nearby: no other station close by reported")
        except (OSError, KeyError, ValueError) as exc:
            data["nearby"] = None
            gaps.append(f"nearby: {exc}"[:200])
        try:
            data["econet"] = stations.econet(now, raw_sink=raw)
        except (net.Throttled, net.BudgetSpent, OSError) as exc:
            data["econet"] = None
            gaps.append(f"econet: {exc}"[:200])
    lines = []
    rows = (data["asos"] or {}).get("rows", [])
    if rows:
        lines.append(f"{data['asos']['station']} last {args.hours} h ({len(rows)} reports, * = special)")
        lines += output.table(["UTC", "T", "Td", "wind", "gust", "precip", "sky"], [
            [_short(r["valid_utc"]) + ("" if r["routine"] else "*"), units.render(r["t2m_k"], "temperature"),
             units.render(r["td2m_k"], "temperature"), units.render(r["wind_ms"], "speed"),
             units.render(r["gust_ms"], "speed") if r["gust_ms"] else "",
             "T" if r["trace"] else units.render(r["precip_since_routine_m"], "length"),
             units.render(r["sky_cover"], "fraction")] for r in rows[-24:]])
    a = data["analysis"]
    if a:
        lines.append(f"{args.analysis.upper()} at {args.at} valid {a['valid_utc']}Z ({a['grid_km']} km to grid point): "
                     f"T {units.render(a['t2m_k'], 'temperature')}, Td {units.render(a['td2m_k'], 'temperature')}, "
                     f"wind {units.render(a['wind10m_ms'], 'speed')}")
    for st in (data.get("nearby") or []):
        last = next((r for r in reversed(st["rows"]) if r.get("t2m_k") is not None), None)
        if last:
            lines.append(f"Nearby station {st['stid']} ({st['name']}; {st['network'] or 'network not given'}; {st['distance_mi']} mi) {_short(last['valid_utc'])}: "
                         f"T {units.render(last['t2m_k'], 'temperature')}")
    ec = data.get("econet")
    if ec and ec["rows"]:
        last = ec["rows"][-1]
        lines.append(f"ECONet {ec['station']} {last['valid_utc'][5:16]}: 2 m {units.render(last.get('t2m_k'), 'temperature')}, "
                     f"9 m {units.render(last.get('t9m_k'), 'temperature')}")
    if getattr(args, "record_raw", False) and raw:
        data["raw_replies"] = raw
    source = f"{(data["asos"] or {}).get("source", obs.IEM)} {args.place}; NOAA {args.analysis.upper()} 2.5 km" + ("; nearby stations from the Weather Service (api.weather.gov)" if data.get("nearby") else "") + ("; NC ECONet (Data provided by the North Carolina State Climate Office)" if data.get("econet") else "")
    rec = output.Record("bb obs", source, _now(), data, runmeta.current(), native_step_h=1.0, gaps=gaps)
    return _finish(args, rec, lines)


# ----- bb nbm ---------------------------------------------------------------------------
def cmd_nbm(args, now: datetime | None = None) -> int:
    now = now or _now()
    place, win = _place_window(args)
    cfg = config.load("models")["nbm"]
    if args.cycle == "latest":
        try:
            cycle = nbm.latest_cycle(now, max_back_h=int(cfg.get("latest_back_h", 12)))
        except LookupError as exc:   # step 1, 1.6: a named gap, never a traceback
            rec = output.Record("bb nbm", "NBM qmd (noaa-nbm-grib2-pds)", _now(),
                                {"place": args.place, "rows": []}, runmeta.current(), gaps=[f"nbm: {exc}"])
            return _finish(args, rec, [f"NBM percentiles at {args.place}: no cycle to read"])
    elif CYCLE.match(args.cycle):
        cycle = nbm.Cycle(datetime.strptime(args.cycle, "%Y%m%dT%HZ").replace(tzinfo=timezone.utc))
    else:
        raise SystemExit("bb nbm: --cycle is latest or YYYYMMDDTHHZ")
    start_h, end_h = cfg["night_local"]["start"], cfg["night_local"]["end"]
    gaps = []
    if win is None:
        fhours = nbm.night_fhours(cycle, place["tz"], start_h, end_h)
        span = f"night from {start_h}:00 local"
    else:
        limit = int(cfg.get("window_max_fhour", 60))
        fhours = casewindow.fhours(cycle.init, win.start, win.end, limit)
        span = f"{win.label()} {_short(ens.utc_text(win.start))} to {_short(ens.utc_text(win.end))} UTC"
        if cycle.init + timedelta(hours=limit) < win.end:
            gaps.append(f"nbm: case window runs past f{limit:03d}; hourly percentiles stop there")
        if not fhours:
            gaps.append("nbm: no forecast hour of this cycle falls in the case window")
    pcts = cfg["temperature_percentiles"]
    try:
        r = nbm.pull_percentiles(cycle, args.place, fhours, pcts) if fhours else None
        rows = r.rows if r else []
    except (net.Throttled, net.BudgetSpent) as exc:
        rows, gaps = [], gaps + [f"nbm: {exc}"]
    by_f: dict[int, dict] = {}
    for row in rows:
        by_f.setdefault(row["fhour"], {"fhour": row["fhour"], "valid_utc": row["valid_utc"]})[f"p{row['percentile']}_k"] = row["value_k"]
    series = [by_f[f] for f in sorted(by_f)]
    lines = [f"NBM 2 m temperature percentiles at {args.place}, {span}"]
    lines += output.table(["valid UTC", "f"] + [f"p{p}" for p in pcts], [
        [f"{s['valid_utc'][4:6]}-{s['valid_utc'][6:8]} {s['valid_utc'][8:10]}Z", s["fhour"]]
        + [units.render(s.get(f"p{p}_k"), "temperature") for p in pcts] for s in series])
    rec = output.Record("bb nbm", "NBM qmd (noaa-nbm-grib2-pds)", _now(),
                        {"place": args.place, "cycle": cycle.label(), "percentiles": pcts, "series": series,
                         "window": _win_data(win)},
                        runmeta.current(), model_run_utc=cycle.init, native_step_h=1.0, gaps=gaps)
    return _finish(args, rec, lines)


# ----- bb point ------------------------------------------------------------------------
def night_end(now: datetime, tz: str, end_local: int) -> datetime:
    from zoneinfo import ZoneInfo
    local = now.astimezone(ZoneInfo(tz))
    day = local.date() if local.hour < end_local else local.date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, end_local, tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def cmd_point(args, now: datetime | None = None) -> int:
    now = now or _now()
    place, win = _place_window(args)
    mcfg = config.load("models")
    pcfg, night = mcfg["point"], mcfg["nbm"]["night_local"]
    end = night_end(now, place["tz"], night["end"]) if win is None else win.end
    gaps: list[str] = []
    jobs = []
    plan = [p for p in pcfg["plan"] if args.source in ("all", p["source"])]
    for step in plan:
        try:
            runs = point.plan_runs(step["source"], now, step["cycles"], end, step.get("skip_newest", 0),
                                   exists=point.idx_exists)
        except (net.Throttled, net.BudgetSpent) as exc:
            gaps.append(f"{step['source']}: {exc}")
            continue
        if not runs:
            gaps.append(f"{step['source']}: no available cycle reaches {end:%Y-%m-%dT%H}Z")
        for r in runs:
            if win is None:
                fhs = point.window_fhours(r.init, place["tz"], night["start"], night["end"], now,
                                          point.max_fhour(r.source, r.init))
            else:
                fhs = casewindow.fhours(r.init, win.start, win.end, point.max_fhour(r.source, r.init), now)
            if fhs:
                jobs.append((r, fhs, pcfg["field_sets"][step["fields"]]))
    result = {"series": {}, "bytes": 0}
    try:
        if jobs:
            result = point.pull(jobs, place, workers=int(pcfg["workers"]))
    except (net.Throttled, net.BudgetSpent, point.OverBudget) as exc:
        gaps.append(f"point: {exc}")
    if result.get("absent_hours"):
        ab = result["absent_hours"]
        gaps.append(f"point: {len(ab)} run-hours not posted (HTTP 404): " + ", ".join(ab[:6])
                    + (" ..." if len(ab) > 6 else ""))
    series = result["series"]
    labels = [r.label for r, _, _ in jobs if r.label in series]
    short = {r.label: f"{r.source}{r.init:%H}z" + (f"m{r.member}" if r.member else "") for r, _, _ in jobs}
    hours = sorted({row["valid_utc"] for lab in labels for row in series[lab]["rows"]})
    t = {lab: {row["valid_utc"]: row.get("t2m_k") for row in series[lab]["rows"]} for lab in labels}
    span = f"night to {end:%m-%d %H}Z" if win is None else f"{win.label()} to {end:%m-%d %H}Z"
    lines = [f"2 m temperature at {args.place}, {len(labels)} runs, {span} (native 1 h; blank = run doesn't cover)"]
    lines += output.table(["UTC"] + [short[l] for l in labels],
                          [[_short(h)] + [units.render(t[l].get(h), "temperature") if t[l].get(h) else "" for l in labels]
                           for h in hours])
    mins = [f"{short[l]} {units.render(min(v for v in t[l].values() if v), 'temperature')}" for l in labels if any(t[l].values())]
    if mins:
        lines.append("night min: " + ", ".join(mins))
    data = {"place": args.place, "night_end_utc": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "series": series, "bytes": result.get("bytes", 0), "window": _win_data(win)}
    newest = max((r.init for r, _, _ in jobs), default=None)
    rec = output.Record("bb point", "NOAA AWS: HRRR, RRFS, REFS members (GRIB2 byte ranges)", _now(), data,
                        runmeta.current(), model_run_utc=newest, native_step_h=1.0, gaps=gaps)
    return _finish(args, rec, lines)


# ----- bb ens --------------------------------------------------------------------------
def night_window(now: datetime, tz: str, start_local: int, end_local: int) -> tuple[datetime, datetime]:
    from zoneinfo import ZoneInfo
    end = night_end(now, tz, end_local)
    d = end.astimezone(ZoneInfo(tz)).date() - timedelta(days=1)
    start = datetime(d.year, d.month, d.day, start_local, tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)
    return start, end


def cmd_ens(args, now: datetime | None = None) -> int:
    now = now or _now()
    place, win = _place_window(args, temperature_only=True)
    mcfg = config.load("models")
    ecfg, night = mcfg["ens"], mcfg["nbm"]["night_local"]
    if win is None:
        start, end = night_window(now, place["tz"], night["start"], night["end"])
    else:
        start, end = win.start, win.end
    pcts = ecfg["percentiles"]
    thr = {f"le_{f}f": units.f_to_k(f) for f in ecfg["thresholds_f"]}
    gaps, out = [], {}
    sources = ["gefs", "ecmwf", "geps"] if args.source == "all" else [args.source]
    limit_s = float(config.load("deadlines").get("ens_source_s", 240))
    stop_at = time.monotonic() + limit_s

    def one(src: str) -> tuple[dict | None, str | None]:
        """The three centres are pulled side by side; each stops at `stop_at` (step 1, 1.6)."""
        try:
            if src == "geps":
                return ens.pull_geps(place, start, end), None
            init = ens.plan_cycle(src, now, end, exists=point.idx_exists)
            if init is None:
                return None, f"{src}: no available cycle reaches {end:%Y-%m-%dT%H}Z"
            return ens.pull_grib(src, init, start, end, place, now=now, deadline=stop_at), None
        except (net.Throttled, net.BudgetSpent, ens.OverBudget) as exc:
            return None, f"{src}: {exc}"

    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        pulled = list(pool.map(one, sources))
    for src, (raw, gap) in zip(sources, pulled):
        if gap:
            gaps.append(gap)
            continue
        if raw.get("stopped_at_deadline"):
            if not raw["members_kept"]:
                gaps.append(f"{src}: no member arrived inside the {limit_s:.0f} s limit (slow data host)")
                continue
            gaps.append(f"{src}: {raw['members_kept']} of {raw['members_available']} members arrived inside "
                        f"the {limit_s:.0f} s limit; the others were not fetched")
        summ = ens.summarize(raw["inst"], raw["period_min"], pcts, thr)
        out[src] = {k: v for k, v in raw.items() if k not in ("inst", "period_min", "period_min_end")} | summ | {"members_raw": raw["inst"]}
    span = "night" if win is None else win.label()
    lines = [f"Ensemble 2 m temperature at {args.place}, {span} {_short(ens.utc_text(start))} to {_short(ens.utc_text(end))} UTC (native 3 h, raw)"]
    rows = []
    for src, o in out.items():
        for r in o["rows"]:
            rows.append([src, _short(r["valid_utc"]), r["members"]] + [units.render(r[f"p{p}_k"], "temperature") for p in pcts])
    lines += output.table(["src", "UTC", "n"] + [f"p{p}" for p in pcts], rows)
    for src, o in out.items():
        nm = o["night_min"]
        if nm.get("members"):
            fr = ", ".join(f"≤{k[3:-1]}°F {units.render(v, 'fraction')}" for k, v in nm["frac_le"].items())
            run = o["init_utc"][5:13].replace("T", " ") + "Z" if o.get("init_utc") else "latest"
            lines.append(f"{src} ({run}, {nm['members']} members) night min p10/p50/p90 "
                         f"{units.render(nm['p10_k'], 'temperature')}/{units.render(nm['p50_k'], 'temperature')}/"
                         f"{units.render(nm['p90_k'], 'temperature')}; members {fr}")
    if "geps" in out and not out["geps"].get("init_utc"):
        gaps.append(out["geps"].get("gap") or "geps: run time unknown")
    newest = max((datetime.fromisoformat(o["init_utc"].replace("Z", "+00:00")) for o in out.values() if o.get("init_utc")), default=None)
    rec = output.Record("bb ens", "GEFS (noaa-gefs-pds), ECMWF ENS (data.ecmwf.int, AWS mirror fallback), GEPS (Open-Meteo)", _now(),
                        {"place": args.place, "night_start_utc": ens.utc_text(start), "night_end_utc": ens.utc_text(end),
                         "percentiles": pcts, "thresholds_f": ecfg["thresholds_f"], "sources": out,
                         "window": _win_data(win)},
                        runmeta.current(), model_run_utc=newest, native_step_h=3.0, gaps=gaps)
    return _finish(args, rec, lines)


# ----- bb official ----------------------------------------------------------------------
def cmd_official(args, now: datetime | None = None) -> int:
    now = now or _now()
    if not args.warnings:
        from bb import official
        return official.main(["--case", args.case] if getattr(args, "case", None) else [])
    cfg = config.load("models")["vtec"]
    start = (now - timedelta(days=args.days)).date()
    end = (now + timedelta(days=1)).date()
    evts, gaps, used = [], [], []
    for ugc in (cfg["zone"], cfg["county"]):
        try:
            evts += vtec.events(ugc, start, end, notes=used, backup=True)
        except (net.Throttled, net.BudgetSpent) as exc:
            gaps.append(f"vtec {ugc}: {exc}")
    gaps += used
    evts = vtec.kville_relevant(evts)
    for e in evts:
        for k in ("issue_utc", "expire_utc", "product_utc"):
            e[k] = e[k].astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if e[k] else None
    evts.sort(key=lambda e: e["issue_utc"] or "")
    lines = [f"NWS warnings for Durham ({cfg['zone']}, {cfg['county']}), {start} to {end}: {len(evts)}"]
    lines += output.table(["issued UTC", "expires UTC", "product", "ugc"], [
        [_short(e["issue_utc"] or ""), _short(e["expire_utc"] or ""), e["name"], e["ugc"]] for e in evts])
    rec = output.Record("bb official", "api.weather.gov alerts" if used else "IEM VTEC archive", _now(),
                        {"start": str(start), "end": str(end), "events": evts}, runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


# ----- bb climo ------------------------------------------------------------------------
def _winters(args) -> list[int]:
    h = config.load("climo")["krdu_history"]
    a = args.first or h["first_winter"]
    b = args.last or h["last_winter"]
    if not h["first_winter"] <= a <= b <= h["last_winter"]:
        raise SystemExit(f"bb climo: winters must lie in {h['first_winter']}-{h['last_winter']}")
    return list(range(a, b + 1))


def cmd_climo(args) -> int:
    """KRDU history for the base rates. `fetch` stores the raw IEM replies (build time, needs
    the network); `nights` reads the stored files and reports night coverage, offline."""
    if args.action == "rates":
        return _climo_rates(args)
    if args.action == "rtma":
        return _climo_rtma(args)
    if args.action == "proxy":
        return _climo_proxy(args)
    if args.action == "checks":
        r = history_check.write_all()
        lines = [f"Past-season checks: {r['nights']} nights, {r['graced']} graced, {r['tented']} tented; "
                 f"written to {config.load('climo')['history_checks']['out_dir']}/"]
        rec = output.Record("bb climo checks", "K-ville labels + KRDU + RTMA (stored)", _now(),
                            {k: v for k, v in r.items() if k != "facts"}, runmeta.current())
        return _finish(args, rec, lines)
    winters = _winters(args)
    rows_out, gaps = [], []
    for w in winters:
        if args.action == "fetch" and (args.force or not climo.winter_path(w).exists()):
            text = climo.fetch_winter(w)
            climo.write_winter(w, text)
        if not climo.winter_path(w).exists():
            gaps.append(f"winter {w}: no stored file (run bb climo fetch)")
            continue
        rows = climo.load_winter(w)
        ns = climo.nights(rows)
        ok = sum(1 for n in ns.values() if n["coverage"]["ok"])
        rows_out.append({"winter": w, "reports": len(rows),
                         "routine": sum(1 for r in rows if r["routine"]),
                         "nights": len(ns), "nights_ok": ok})
    if args.action == "fetch":
        climo.write_sums()
    lines = [f"KRDU history, winters {winters[0]}-{winters[-1]} (1 Dec to 31 Mar)"]
    lines += output.table(["winter", "reports", "routine", "nights", "usable"], [
        [r["winter"], r["reports"], r["routine"], r["nights"], r["nights_ok"]] for r in rows_out])
    rec = output.Record(f"bb climo {args.action}", "IEM ASOS archive (stored)", _now(),
                        {"winters": rows_out}, runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


def _climo_rtma(args) -> int:
    """RTMA 2 m temperature history at the arbiter point and KRDU (build time, network)."""
    r = config.load("climo")["rtma_history"]
    a, b = args.first or r["first_winter"], args.last or r["last_winter"]
    if not r["first_winter"] <= a <= b <= r["last_winter"]:
        raise SystemExit(f"bb climo rtma: winters must lie in {r['first_winter']}-{r['last_winter']}")
    out, gaps = [], []
    for w in range(a, b + 1):
        if args.force or not rtmahist.winter_path(w).exists():
            rtmahist.write_winter(w, rtmahist.fetch_winter(w))
        rows = rtmahist.load_winter(w)
        miss = [x["valid_utc"] for x in rows if x["gap"]]
        gaps += [f"rtma {t}: missing" for t in miss]
        out.append({"winter": w, "hours": len(rows), "missing": len(miss)})
    lines = [f"RTMA 2 m temperature at {', '.join(r['points'])}, winters {a}-{b}"]
    lines += output.table(["winter", "hours", "missing"], [[o["winter"], o["hours"], o["missing"]] for o in out])
    rec = output.Record("bb climo rtma", "NOAA RTMA (AWS archive)", _now(), {"winters": out},
                        runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


def _climo_proxy(args) -> int:
    """RTMA at the arbiter point minus KRDU, by night type (offline, from stored files)."""
    t = proxy.write_all()
    lines = [f"Proxy offset, RTMA at {t['point']} minus KRDU, {t['hours_paired']} hours paired"]
    rows = []
    for k, v in t["by_type"]["learning"].items():
        if v["nights"]:
            rows.append([k, v["nights"], units.render_delta(v["mean_k"])])
    lines += output.table(["night type", "nights", "21:00-02:00 mean"], rows)
    rec = output.Record("bb climo proxy", "RTMA + KRDU history (stored)", _now(), t, runmeta.current())
    return _finish(args, rec, lines)


def _climo_rates(args) -> int:
    t = baserate.write_all()
    lines = [f"K-ville base rates, KRDU winters {t['winters'][0]}-{t['winters'][1]}: "
             f"{t['nights_used']} nights in the weeks, written to {config.load('climo')['base_rates']['out_dir']}/"]
    rows = []
    for wk in t["weeks"]:
        r = wk["rates"]
        rows.append([wk["label"], wk["nights"]] + [
            "—" if r[f"weighted.{cp}.all"]["p"] is None else f"{round(100 * r[f'weighted.{cp}.all']['p'])}%"
            for cp in ("midnight", "s_sun_thu", "s_fri_sat", "dawn")])
    lines += output.table(["week", "nights", "by 00:00", "by 01:00", "by 02:30", "by 07:00"], rows)
    rec = output.Record("bb climo rates", "KRDU history (stored)", _now(), t, runmeta.current())
    return _finish(args, rec, lines)


def _backtest_fit(args) -> int:
    """Calibration fit: leave-one-winter-out predictions and full-data coefficients (prereg 3-5)."""
    res = btfit.run()
    d = btfit.write(res)
    lines = [f"Calibration fit written to {d.relative_to(config.ROOT)}/ (variants: {', '.join(res['variants'])})"]
    rows = [[k.replace("|", " "), n] for k, n in sorted(res["counts"].items()) if k.endswith("|A")]
    lines += output.table(["cell (model A)", "nights"], rows)
    gaps = [] if res["model_b_evaluated"] else ["model B not fitted: ECMWF does not cover every winter"]
    rec = output.Record("bb backtest fit", "stored backtest features + labels", _now(),
                        {"counts": res["counts"], "model_b_evaluated": res["model_b_evaluated"]}, runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


def _backtest_score(args) -> int:
    """Stage 2 bar, R7 offset table, shipped version, variants and threshold-integrated Brier."""
    r = btscore.run()
    d = btscore.write(r)
    g, s = r["cells"]["16:22|s"], r["shipped"]["16:22|s"]
    lines = [f"Backtest scores written to {d.relative_to(config.ROOT)}/",
             f"Gate cell (16:22, S), model A: BSS {g['bss']} [90% {g['bss_lo']}, {g['bss_hi']}], bias {g['cal_large']:+}: "
             f"bar {'met' if g['pass']['bar'] else 'NOT met'}; shipped (offset spread): BSS {s['bss']} [{s['bss_lo']}, {s['bss_hi']}], "
             f"bias {s['cal_large']:+}: bar {'met' if s['pass']['bar'] else 'NOT met'}"]
    gaps = [] if r["model_b_evaluated"] else ["model B not evaluated: ECMWF does not cover every winter"]
    rec = output.Record("bb backtest score", "stored backtest features + labels + KRDU history", _now(),
                        {"gate": g, "shipped_gate": s}, runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


def _backtest_lead(args) -> int:
    """Nights 2-7 inputs (prereg section 11): fetch missing winters, report coverage."""
    from bb import btlead
    n = config.load("backtest")["nights"]
    first, last = args.first or n["first_winter"], args.last or n["last_winter"]
    if not n["first_winter"] <= first <= last <= n["last_winter"]:
        raise SystemExit(f"bb backtest: winters must lie in {n['first_winter']}-{n['last_winter']}")
    gaps, cover = [], {}
    for w in range(first, last + 1):
        if args.force or not btlead.winter_path(w).exists():
            btlead.write_winter(w, btlead.fetch_winter(w))
        rows = btlead.load_winter(w)
        have = {(r["night"], r["lead"], r["product"]) for r in rows if r["field"] != "gap"}
        g = {(r["night"], r["lead"], r["product"]) for r in rows if r["field"] == "gap"}
        cover[w] = {p: len({k for k in have if k[2] == p}) for p in ("core", "qmd", "tmin")}
        if g:
            gaps.append(f"winter {w}: {len(g)} night x lead x product with no usable run")
    lines = ["Nights 2-7 inputs, (night, lead) pairs with data:"]
    lines += output.table(["winter", "NBM core", "NBM qmd", "GEFS TMIN"],
                          [[w, c["core"], c["qmd"], c["tmin"]] for w, c in cover.items()])
    rec = output.Record("bb backtest lead", "NOAA NBM, GEFS (AWS archives)", _now(), {"coverage": cover},
                        runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


def _backtest_leadfit(args) -> int:
    """Nights 2-7 pooled lead-aware fit and its scores (prereg section 11)."""
    from bb import btleadfit
    r = btleadfit.run()
    d = btleadfit.write(r)
    lines = [f"Nights 2-7 fit and scores written to {d.relative_to(config.ROOT)}/"]
    rows = []
    for c, cell in r["cells"].items():
        for lead, s in cell["shipped_per_lead"].items():
            rows.append([c, lead, s["nights"], s["bss"], f"[{s['bss_lo']}, {s['bss_hi']}]", f"{s['cal_large']:+}",
                         "yes" if s["interval_excludes_0"] else "no"])
    lines += output.table(["checkpoint", "lead", "pairs", "BSS", "90%", "bias", "swaps allowed"], rows)
    gaps = [f"{c}: shown-wrong test tripped: {k}" for c, cell in r["cells"].items()
            for k, v in cell["shown_wrong"].items() if v]
    rec = output.Record("bb backtest leadfit", "stored nights 2-7 inputs + labels + KRDU history", _now(),
                        {c: {"actionable_leads": cell["actionable_leads"], "shown_wrong": cell["shown_wrong"]}
                         for c, cell in r["cells"].items()}, runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


def _backtest_ecall(args) -> int:
    """E_call replay of the last two seasons, ranking skill, offset cross-check (prereg 12)."""
    from bb import btecall
    r = btecall.run()
    d = btecall.write(r)
    lines = [f"E_call replay written to {d.relative_to(config.ROOT)}/"]
    for iss, x in r["replay"].items():
        lines.append(f"{iss}: {x['scored']} nights scored ({x['decided']} already decided), Brier {x['brier']}, "
                     f"BSS vs climatology {x['bss_clim']} [90% {x['bss_clim_90'][0]}, {x['bss_clim_90'][1]}]")
    rk, o = r["ranking"], r["offset"]["fits"]["0"]
    lines.append(f"Ranking skill (top 2 per week): {rk['skill']} [90% {rk['skill_90'][0]}, {rk['skill_90'][1]}]")
    lines.append(f"Offset cross-check (app - KRDU): {units.render_delta(o['offset_k'])} "
                 f"[90% {units.render_delta(o['lo_k'])}, {units.render_delta(o['hi_k'])}]")
    gaps = ["offset interval excludes zero: class A call for Owner"] if o["excludes_zero"] else []
    rec = output.Record("bb backtest ecall", "grace labels + stored backtest inputs + KRDU history", _now(),
                        {"replay": {k: {kk: v[kk] for kk in ("scored", "decided", "brier", "bss_clim", "bss_clim_90")}
                                    for k, v in r["replay"].items()},
                         "ranking": {"skill": rk["skill"], "skill_90": rk["skill_90"]}, "offset": r["offset"]["fits"]},
                        runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


def _backtest_ecmwf(args) -> int:
    """ECMWF ENS from the AWS mirror: missing AWS winters (2025-26), or the WB2-vs-AWS check."""
    import json as _json
    from datetime import date as _date, timedelta as _td
    from concurrent.futures import ThreadPoolExecutor
    from bb import btecmwf, btens
    b = config.load("backtest")
    e = b["ecmwf"]
    gaps, data, lines = [], {}, []
    if args.action == "ecmwf":
        winters = [w for w in e["aws_winters"] if (args.first or 0) <= w <= (args.last or 9999)]
        for w in winters:
            if btens.winter_path("ecmwf", w).exists() and not args.force:
                continue
            ds = [d for d in backtest.night_dates() if backtest.winter_of(d) == w]
            with ThreadPoolExecutor(int(b["ens"]["nights_in_parallel"])) as pool:
                rows = [r for part in pool.map(btecmwf.night_rows, ds) for r in part]
            g = sum(1 for r in rows if r["kind"] == "gap")
            if g == len(ds):
                gaps.append(f"ecmwf winter {w}: every night a gap; nothing written")
                continue
            btens.write_winter("ecmwf", w, rows)
            data[w] = {"nights": len(ds), "gaps": g}
            lines.append(f"ECMWF winter {w}: {len(ds) - g} of {len(ds)} nights")
            if g:
                gaps.append(f"ecmwf winter {w}: {g} nights with no usable run")
    else:
        a, z = (_date.fromisoformat(e["xcheck_nights"][k]) for k in ("first", "last"))
        ds = [a + _td(days=i) for i in range((z - a).days + 1)]
        with ThreadPoolExecutor(int(b["ens"]["nights_in_parallel"])) as pool:
            aws = [r for part in pool.map(lambda d: btecmwf.night_rows(d, aws=True), ds) for r in part]
        wb2 = [r for r in btens.load_winter("ecmwf", a.year) if a.isoformat() <= r["night"] <= z.isoformat()]
        data = btecmwf.xcheck(aws, wb2) | {"aws_gap_nights": sum(1 for r in aws if r["kind"] == "gap")}
        (config.ROOT / e["xcheck_out"]).write_text(_json.dumps(data, indent=1, sort_keys=True) + "\n")
        lines.append(f"WB2 vs AWS ECMWF, {len(ds)} nights: {data['values_matched']} values matched, "
                     f"mean difference {data['mean_diff_k']} K, mean absolute {data['mean_abs_diff_k']} K, "
                     f"frac at S differs by {data['frac_s_mean_abs_diff']} on average")
    if btecmwf.AWS_ERRORS:
        gaps.append("AWS pull failures: " + ", ".join(f"{k} x{v}" for k, v in btecmwf.AWS_ERRORS.most_common()))
    if btecmwf.MIRRORS:
        lines.append("ECMWF mirrors used: " + ", ".join(f"{k} x{v}" for k, v in btecmwf.MIRRORS.most_common()))
    rec = output.Record(f"bb backtest {args.action}", "ECMWF ENS (open-data mirrors: Google in the build container, else AWS)", _now(), data,
                        runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines or ["nothing to fetch"])


# ----- bb backtest ---------------------------------------------------------------------
def cmd_backtest(args) -> int:
    if args.action in ("nbm", "nbm-features"):
        return _backtest_nbm(args)
    if args.action in ("ens", "ens-features"):
        return _backtest_ens(args)
    if args.action == "fit":
        return _backtest_fit(args)
    if args.action == "score":
        return _backtest_score(args)
    if args.action == "lead":
        return _backtest_lead(args)
    if args.action == "leadfit":
        return _backtest_leadfit(args)
    if args.action == "ecall":
        return _backtest_ecall(args)
    if args.action in ("ecmwf", "ecmwf-xcheck"):
        return _backtest_ecmwf(args)
    if args.action == "card":
        from bb import btcard
        p = btcard.write()
        rec = output.Record("bb backtest card", "stored score files", _now(), {"path": str(p.relative_to(config.ROOT))},
                            runmeta.current())
        return _finish(args, rec, [f"Backtest card written to {p.relative_to(config.ROOT)}"])
    s = backtest.write_nights()
    out = config.load("backtest")["out_dir"]
    lines = [f"K-ville backtest nights: {s['nights']} ({s['usable']} usable), written to {out}/",
             "Share of nights with the app at or below the line (zero offset, w32 mixture):"]
    rows = [[src.upper() if src == "krdu" else "RTMA 27708"] +
            [f"{round(100 * s['rate'][f'{src}_{c}'])}%" for c in backtest.CPS] for src in ("krdu", "rtma")]
    lines += output.table(["truth", "by S", "by 02:00", "by 06:00"], rows)
    lines.append(f"KRDU and RTMA disagree at S on {s['krdu_rtma_disagree_s']} nights")
    rec = output.Record("bb backtest nights", "KRDU + RTMA history (stored)", _now(), s, runmeta.current())
    return _finish(args, rec, lines)


def _backtest_nbm(args) -> int:
    from bb import btnbm
    n = config.load("backtest")["nights"]
    first, last = args.first or n["first_winter"], args.last or n["last_winter"]
    if not n["first_winter"] <= first <= last <= n["last_winter"]:
        raise SystemExit(f"bb backtest: winters must lie in {n['first_winter']}-{n['last_winter']}")
    winters, gaps, lines = list(range(first, last + 1)), [], []
    if args.action == "nbm":
        for w in winters:
            if btnbm.winter_path(w).exists() and not args.force:
                continue
            btnbm.write_winter(w, btnbm.fetch_winter(w))
    have = [w for w in winters if btnbm.winter_path(w).exists()]
    gaps += [f"winter {w}: no stored NBM file (run bb backtest nbm)" for w in winters if w not in have]
    for w in have:
        g = sum(1 for r in btnbm.load_winter(w) if r["field"] == "gap")
        if g:
            gaps.append(f"winter {w}: {g} night/issuance products with no NBM run on AWS")
    path, count = btnbm.write_features(have)
    lines.append(f"NBM backtest features: {count} rows (night x issuance x point), winters {have}, written to {path.relative_to(config.ROOT)}")
    rec = output.Record(f"bb backtest {args.action}", "NOAA NBM (AWS archive)", _now(),
                        {"winters": have, "rows": count}, runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


def _backtest_ens(args) -> int:
    from bb import btens
    b = config.load("backtest")
    n = b["nights"]
    first, last = args.first or n["first_winter"], args.last or n["last_winter"]
    if not n["first_winter"] <= first <= last <= n["last_winter"]:
        raise SystemExit(f"bb backtest: winters must lie in {n['first_winter']}-{n['last_winter']}")
    winters, gaps = list(range(first, last + 1)), []
    sources = b["ens"]["sources"]
    if args.action == "ens":
        for src in sources:
            for w in winters:
                if btens.winter_path(src, w).exists() and not args.force:
                    continue
                rows = [r for d in backtest.night_dates() if backtest.winter_of(d) == w for r in btens.night_rows(src, d)]
                btens.write_winter(src, w, rows)
    for src in sources:
        for w in winters:
            if not btens.winter_path(src, w).exists():
                gaps.append(f"{src} winter {w}: no stored file")
                continue
            g = sum(1 for r in btens.load_winter(src, w) if r["kind"] == "gap")
            if g:
                gaps.append(f"{src} winter {w}: {g} nights with no usable run")
    path, count = btens.write_features(sources, winters)
    lines = [f"Ensemble backtest features: {count} rows (night x source), written to {path.relative_to(config.ROOT)}"]
    rec = output.Record(f"bb backtest {args.action}", "GEFS (noaa-gefs-pds), ECMWF ENS (ecmwf-forecasts AWS)", _now(),
                        {"winters": winters, "rows": count}, runmeta.current(), gaps=gaps)
    return _finish(args, rec, lines)


# ----- bb pull -------------------------------------------------------------------------
def cmd_pull(args, now: datetime | None = None) -> int:
    """Everything the K-ville baseline needs, one record per source, then one summary
    record listing the refs. Each step that fails becomes a gap; the pull always finishes."""
    import contextlib
    import io
    import time as _time
    if getattr(args, "quick", False):
        from bb import quickpull
        if args.full:
            raise SystemExit("bb pull: --quick or --full, not both")
        if not args.case:
            raise SystemExit("bb pull --quick needs --case")
        return quickpull.main(["--case", args.case])
    if args.place is None and args.case and output.CASE_ID.match(args.case) \
            and (config.ROOT / "cases" / args.case / "question.json").is_file():
        from bb import fullpull
        run = args.run or os.environ.get("BLUEBIRD_RUN_ID")
        if not run:
            raise SystemExit("bb pull --full for a framed case needs --run")
        return fullpull.main(["--case", args.case, "--run", run] + (["--playbook", args.playbook] if args.playbook else []))
    args.place = args.place or "kville"
    case = _case(args)
    ns = argparse.Namespace
    steps = [
        ("obs", cmd_obs, ns(case=case, place="krdu", hours=12, analysis="rtma", at=args.place, stations=True,
                            record_raw=args.record_raw)),
        ("official", cmd_official, ns(case=case, warnings=True, days=2)),
        ("nbm", cmd_nbm, ns(case=case, place=args.place, cycle="latest")),
        ("point", cmd_point, ns(case=case, place=args.place, source="all")),
        ("ens", cmd_ens, ns(case=case, place=args.place, source="all")),
    ]
    results, gaps = [], []
    t_all = _time.monotonic()
    for name, fn, a in steps:
        LAST.clear()
        t0 = _time.monotonic()
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                fn(a)
            status = "ok" if not LAST.get("gaps") else "partial"
        except SystemExit as exc:
            status = f"failed: {exc}"[:120]
        except Exception as exc:  # noqa: BLE001 - one source must not stop the pull
            status = f"failed: {type(exc).__name__}: {exc}"[:120]
        results.append({"step": name, "ref": LAST.get("ref"), "status": status,
                        "seconds": round(_time.monotonic() - t0, 1), "gaps": LAST.get("gaps", [])})
        if status.startswith("failed"):
            gaps.append(f"{name}: {status}")
    total = round(_time.monotonic() - t_all, 1)
    usage = net.default().usage()
    lines = [f"bb pull for {args.place}: {sum(r['status'] == 'ok' for r in results)} ok, "
             f"{sum(r['status'] == 'partial' for r in results)} partial, "
             f"{sum(r['status'].startswith('failed') for r in results)} failed, {total} s"]
    lines += output.table(["step", "ref", "s", "status"], [[r["step"], r["ref"] or "-", r["seconds"], r["status"][:60]] for r in results])
    for r in results:
        for g in r["gaps"][:3]:
            lines.append(f"  {r['step']} gap: {g[:150]}")
    lines.append("requests: " + ", ".join(f"{h} {u['requests']}" for h, u in usage.items()))
    rec = output.Record("bb pull", "bb pull (obs, official, nbm, point, ens)", _now(),
                        {"place": args.place, "steps": results, "seconds": total, "http": usage},
                        runmeta.current(), gaps=gaps)
    rec.gaps = sorted(set(rec.gaps))
    _, text = output.emit(rec, case, lines)
    sys.stdout.write(text)
    return 0 if not gaps else 1


# ----- parser ---------------------------------------------------------------------------
def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bb", description="Bluebird workstation")
    p.add_argument("--case", default=None, help="case id (default BLUEBIRD_CASE or scratch)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("show", help="slice a saved output")
    s.add_argument("ref")
    s.add_argument("--path", default=None)
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("obs", help="airport observations and RTMA/URMA")
    s.add_argument("--place", default=None, help="station place: any place (default: the case's own place "
                   "when it has no preset entry, else krdu)")
    s.add_argument("--hours", type=int, default=12, choices=range(1, 73), metavar="1-72")
    s.add_argument("--analysis", default="rtma", choices=["rtma", "urma", "none"])
    s.add_argument("--at", default=None, help="analysis point: any place (default as --place, else kville)")
    s.add_argument("--stations", action="store_true", help="add Synoptic stations and ECONet DURH")
    s.add_argument("--record-raw", action="store_true", help="keep the stations' replies (keys removed)")
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_obs)

    s = sub.add_parser("nbm", help="NBM temperature percentiles for the coming night")
    s.add_argument("--place", default=None, help="default: the case's place, else kville")
    s.add_argument("--cycle", default="latest")
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_nbm)

    s = sub.add_parser("point", help="hourly HRRR (time-lagged), RRFS and REFS at a point")
    s.add_argument("--place", default=None, help="default: the case's place, else kville")
    s.add_argument("--source", default="all", choices=["all", "hrrr", "rrfs", "refs"])
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_point)

    s = sub.add_parser("ens", help="GEFS, ECMWF and GEPS members: own percentiles and overnight minima")
    s.add_argument("--place", default=None, help="default: the case's place, else kville")
    s.add_argument("--source", default="all", choices=["all", "gefs", "ecmwf", "geps"])
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_ens)

    s = sub.add_parser("pull", help="everything the K-ville baseline needs, in one go")
    s.add_argument("--place", default=None, help="K-ville form (default kville); omit with a framed case")
    s.add_argument("--run", default=None, help="run id: the framed-case form writes the run's baseline inputs")
    s.add_argument("--playbook", default=None, help="framed-case form: checked against question.json")
    s.add_argument("--full", action="store_true", help="the full pull (everything the K-ville baseline needs)")
    s.add_argument("--quick", action="store_true", help="the quick take's pull: snapshot + fresh NWS (level 3.3)")
    s.add_argument("--record-raw", action="store_true", help="keep the stations' replies (keys removed)")
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_pull)

    s = sub.add_parser("official", help="NWS forecast, alerts and discussion, WPC and SPC odds at a point; --warnings: Durham history")
    s.add_argument("--warnings", action="store_true")
    s.add_argument("--days", type=int, default=2, choices=range(0, 31), metavar="0-30")
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_official)

    s = sub.add_parser("climo", help="KRDU history for the K-ville base rates")
    s.add_argument("action", choices=["fetch", "nights", "rates", "rtma", "proxy", "checks"])
    s.add_argument("--from", dest="first", type=int, default=None)
    s.add_argument("--to", dest="last", type=int, default=None)
    s.add_argument("--force", action="store_true", help="fetch again winters already stored")
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_climo)

    s = sub.add_parser("backtest", help="K-ville backtest and calibration (level 2.3)")
    s.add_argument("action", choices=["nights", "nbm", "nbm-features", "ens", "ens-features", "fit", "score", "lead", "leadfit", "ecall", "ecmwf", "ecmwf-xcheck", "card"])
    s.add_argument("--from", dest="first", type=int, default=None)
    s.add_argument("--to", dest="last", type=int, default=None)
    s.add_argument("--force", action="store_true", help="fetch again winters already stored")
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_backtest)

    s = sub.add_parser("grace", help="K-ville baseline: nights 1-7 as app cards (level 2.4)")
    s.add_argument("--slot", required=True, help="the writer slot that owns the K-ville cards")
    s.add_argument("--date", help="issuance date YYYY-MM-DD (default today, Eastern)")
    s.add_argument("--case", default=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_grace)

    s = sub.add_parser("ledger", help="K-ville predictions and outcomes (level 2.4)", add_help=False)
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_ledger)

    s = sub.add_parser("readings", help="Owner's hand readings of the app (level 2.5, R9)", add_help=False)
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_readings)

    s = sub.add_parser("brief", help="write one seat's round-one brief (level 3.1)", add_help=False)
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_brief)

    s = sub.add_parser("staff", help="which seats work a case, on which model (level 3.2)", add_help=False)
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_staff)

    s = sub.add_parser("baseline", help="p_base for framed events outside K-ville (level 3.2)", add_help=False)
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_baseline)

    s = sub.add_parser("assemble", help="accepted moves applied to every member, inside the caps (level 3.2)", add_help=False)
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_assemble)

    s = sub.add_parser("gate", help="does the K-ville night desk convene tonight? (level 3.2)", add_help=False)
    s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_gate)

    for name, helptext in (("render", "fill {{ref:...}} placeholders with numbers (level 3.2)"),
                           ("lint", "the number check: no untraced numbers (level 3.2)"),
                           ("snapshot", "what the quick take reads, per home base and plan (level 3.3)"),
                           ("plans", "the Plans Registry: ingest the Registrar's staging file, list plans (level 4.3)"),
                           ("scout-ingest", "validate the Scout's YAML into scout.json (level 4.4b)"),
                           ("rain", "NBM chance of measurable rain and amounts over a window (level 4.4a)"),
                           ("page", "the designed briefing page: bundle it, open it, say what to fix (24 Dec 2026)"),
                           ("budget", "may a case run at this tier? (level 3.3)"),
                           ("doctor", "health checks, worst first, each with its runbook fix (level 5.1)"),
                           ("watchdog", "missed, stalled or failed runs; the hourly watchdog's driver (level 5.1)")):
        s = sub.add_parser(name, help=helptext, add_help=False)
        s.add_argument("rest", nargs=argparse.REMAINDER)
        s.set_defaults(fn={"render": cmd_render, "lint": cmd_lint}.get(name, lambda a: 2))
    return p


def cmd_gate(args) -> int:
    from bb import gate
    return gate.main(args.rest)


def cmd_render(args) -> int:
    from bb import render
    return render.main(args.rest)


def cmd_lint(args) -> int:
    from bb import lint
    return lint.main(args.rest)


def cmd_assemble(args) -> int:
    from bb import assemble
    return assemble.main(args.rest)


def cmd_baseline(args) -> int:
    from bb import baseline
    return baseline.main(args.rest)


def cmd_staff(args) -> int:
    from bb import staff
    return staff.main(args.rest)


def cmd_brief(args) -> int:
    from bb import brief
    return brief.main(args.rest)


def cmd_grace(args) -> int:
    from bb import gracerun
    return gracerun.main(["--slot", args.slot] + (["--date", args.date] if args.date else []))


def cmd_ledger(args) -> int:
    from bb import ledger
    return ledger.main(args.rest)


def cmd_readings(args) -> int:
    from bb import readings
    return readings.main(args.rest)


# Level 3.2 commands parse their own options; argparse's REMAINDER can't take an option first
# ("bb staff --case x"), so they are handed their arguments before the top-level parser runs.
PASSTHROUGH = {"staff": "staff", "baseline": "baseline", "assemble": "assemble", "gate": "gate",
               "render": "render", "lint": "lint", "snapshot": "snapshot",
               "budget": "budget", "runs": "modelruns", "initcheck": "initcheck", "trend": "trend", "sounding": "sounding",
               "wn3": "wn3cli", "preflight": "preflight", "rehearse": "rehearse",
               "plans": "plans", "scout-ingest": "scoutingest", "rain": "raincli",
               "doctor": "doctor", "watchdog": "watchdog", "page": "pagecheck"}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from bb import evalcase   # level 3.4 seat evals: answer from a frozen case, never live
    replayed = evalcase.replay_for(argv)
    if replayed is not None:
        code, text = replayed
        print(text, end="" if text.endswith("\n") else "\n", file=sys.stdout if code in (0, 1) else sys.stderr)
        return code
    if argv and argv[0] == "official" and "--warnings" not in argv:
        from bb import official      # level 3.4: point products; --warnings keeps the level 2.1 path
        return official.main(argv[1:])
    if argv and argv[0] in PASSTHROUGH:
        import importlib
        return importlib.import_module(f"bb.{PASSTHROUGH[argv[0]]}").main(argv[1:])
    args = parser().parse_args(argv)
    try:
        return args.fn(args)
    except output.OutputError as exc:
        print(f"bb: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
