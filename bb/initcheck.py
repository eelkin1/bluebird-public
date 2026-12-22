"""`bb initcheck`: is each model starting from reality? (level 3.4 segment 4)

Product Document section 6: "`bb initcheck` compares each model's first hours with the
RTMA/URMA analysis and with the station"; section 8: it "flags a model only when it is off from
both the analysis and the station by more than 2°F"; Observations tab step 2: report, per model,
temperature and dew point error now against each, and say which model is closest to reality.

The check is made at one valid time V, the newest analysis hour (RTMA first, URMA if RTMA has
none in `analysis_back_h`). For each model in config (hourly HRRR and RRFS) the newest
`cycles_per_model` runs that started at least an hour before V are read at forecast hour
f = V - init (a native hour; nothing interpolated) at the point, and at the station if that is a
different place. Station: the report nearest V within `station_tolerance_min`.

A model is flagged when its 2 m temperature error is beyond `flag_delta_k` against BOTH the
analysis and the station, in the same direction (JC-62). Dew point errors are reported, never
flagged. Errors are model minus observed, kelvin inside, °F on screen.

    bb initcheck [--place KEY] [--station KEY] [--case CASE]

`--apply [--night D]` (level 4.1, bb/nightcheck.py): the K-ville 9:45 pm check, code-only: KRDU's
lowest report 18:00-21:34 (x_obs of the scored 21:34 model) and the INIT_ERROR_PERSIST corrected
curve (e_now * exp(-h/tau)), recorded as a shadow, not counted. Seats are refused it by the hook.
Exit 0: no gaps. Exit 1: gaps (missing analysis, station or a model). Exit 2: bad arguments.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

from bb import analysis, cards, config, grib, net, obs, output, point, runmeta, units

COMMAND = "bb initcheck"


def _cfg() -> dict:
    return config.load("initcheck")


def _utc(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# ----- pure core ------------------------------------------------------------------------
def nearest_report(rows: list[dict], valid: datetime, tol_min: float) -> dict | None:
    best = None
    for r in rows:
        if r.get("t2m_k") is None:
            continue
        d = abs((_utc(r["valid_utc"]) - valid).total_seconds()) / 60
        if d <= tol_min and (best is None or d < best[0]):
            best = (d, r)
    return best[1] if best else None


def _err(model: float | None, ref: float | None) -> float | None:
    return None if model is None or ref is None else round(model - ref, 2)


def compare(anl: dict | None, station: dict | None, models: list[dict], flag_k: float) -> dict:
    """anl {t2m_k, td2m_k}; station {t2m_k, td2m_k}; models [{label, source, init_utc, fhour,
    at_point: {t2m_k, td2m_k}, at_station: {...}}] -> rows with errors, flag and the closest."""
    rows = []
    for m in models:
        p, s = m.get("at_point") or {}, m.get("at_station") or m.get("at_point") or {}
        r = {k: m[k] for k in ("label", "source", "init_utc", "fhour")}
        r["t_err_anl_k"] = _err(p.get("t2m_k"), (anl or {}).get("t2m_k"))
        r["t_err_stn_k"] = _err(s.get("t2m_k"), (station or {}).get("t2m_k"))
        r["td_err_anl_k"] = _err(p.get("td2m_k"), (anl or {}).get("td2m_k"))
        r["td_err_stn_k"] = _err(s.get("td2m_k"), (station or {}).get("td2m_k"))
        a, b = r["t_err_anl_k"], r["t_err_stn_k"]
        r["flag"] = (a is not None and b is not None and abs(a) > flag_k and abs(b) > flag_k
                     and (a > 0) == (b > 0))
        errs = [abs(x) for x in (a, b) if x is not None]
        r["t_abs_err_k"] = round(sum(errs) / len(errs), 2) if errs else None
        rows.append(r)
    scored = [r for r in rows if r["t_abs_err_k"] is not None]
    closest = min(scored, key=lambda r: r["t_abs_err_k"])["label"] if scored else None
    return {"models": rows, "closest": closest, "flagged": [r["label"] for r in rows if r["flag"]]}


# ----- fetching -------------------------------------------------------------------------
def latest_analysis(place: dict, now: datetime, cfg: dict, getter) -> tuple[dict | None, list[str]]:
    gaps = []
    base = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for kind in cfg["analysis_order"]:
        for h in range(int(cfg["analysis_back_h"]) + 1):
            valid = base - timedelta(hours=h)
            try:
                a = analysis.point(kind, valid, place["lat"], place["lon"], getter=getter)
                return a | {"valid": valid}, gaps
            except (net.Throttled, net.BudgetSpent):
                raise
            except (OSError, LookupError, ValueError):
                continue
        gaps.append(f"{kind}: no analysis in the last {cfg['analysis_back_h']} h")
    return None, gaps


def model_values(valid: datetime, now: datetime, places: dict[str, dict], cfg: dict,
                 getter) -> tuple[list[dict], list[str]]:
    gaps: list[str] = []
    jobs = []
    for src in cfg["models"]:
        try:
            runs = point.plan_runs(src, now, int(cfg["cycles_per_model"]) + 1, valid,
                                   exists=lambda u: point.idx_exists(u, getter),
                                   max_back_h=int(cfg["max_back_h"]))
        except (net.Throttled, net.BudgetSpent) as e:
            gaps.append(f"{src}: {e}")
            continue
        runs = [r for r in runs if r.init <= valid - timedelta(hours=1)][: int(cfg["cycles_per_model"])]
        if not runs:
            gaps.append(f"{src}: no run covers {valid:%d %H}Z yet")
        for r in runs:
            jobs.append((r, [int((valid - r.init).total_seconds() // 3600)], ["t2m_k", "td2m_k"]))
    vals: dict[str, dict] = {}
    for name, pl in places.items():
        try:
            res = point.pull(jobs, pl, getter=getter) if jobs else {"series": {}}
        except (net.Throttled, net.BudgetSpent, point.OverBudget, OSError) as e:
            gaps.append(f"models at {name}: {e}"[:160])
            continue
        for lab, ser in res["series"].items():
            row = (ser["rows"] or [{}])[0]
            vals.setdefault(lab, {"label": lab, "source": ser["source"], "init_utc": ser["init_utc"],
                                  "fhour": row.get("fhour")})[name] = {k: row.get(k) for k in ("t2m_k", "td2m_k")}
    return list(vals.values()), gaps


def gather(place_key: str, station_key: str, now: datetime, getter=grib.http_get) -> tuple[dict, list[str]]:
    cfg = _cfg()
    place, station = config.place(place_key), config.place(station_key)
    if not station.get("asos"):
        from bb import anyplace       # any place: the nearest airport station
        near = anyplace.nearest_asos(float(station["lat"]), float(station["lon"]))
        if not near:
            raise ValueError(f"{station_key} has no ASOS station")
        station = dict(station, asos=near["asos"], lat=near["lat"], lon=near["lon"])
    anl, gaps = latest_analysis(place, now, cfg, getter)
    if anl is None:
        return {"place": place_key, "station": station_key, "analysis": None}, gaps + ["no analysis: nothing to check against"]
    valid = anl.pop("valid")
    stn_row = None
    try:
        got = obs.asos(station_key, valid - timedelta(minutes=90), now, getter=getter, backup=True)
        rows = got["rows"]
        if got.get("source", obs.IEM) != obs.IEM:
            gaps.append(f"nothing from Iowa State: airport reports from {got['source']}")
        stn_row = nearest_report(rows, valid, float(cfg["station_tolerance_min"]))
        if stn_row is None:
            gaps.append(f"{station['asos']}: no report within {cfg['station_tolerance_min']} min of {valid:%H}Z")
    except (net.Throttled, net.BudgetSpent, OSError, ValueError) as e:
        gaps.append(f"{station['asos']}: {e}"[:160])
    places = {"at_point": place} | ({} if station_key == place_key else {"at_station": station})
    models, g = model_values(valid, now, places, cfg, getter)
    gaps += g
    res = compare(anl, stn_row, models, float(cfg["flag_delta_k"]))
    return {"place": place_key, "station": station_key, "valid_utc": cards.utc_text(valid),
            "analysis": anl, "station_report": stn_row, "flag_delta_k": cfg["flag_delta_k"]} | res, gaps


def lines_for(d: dict) -> list[str]:
    if not d.get("analysis"):
        return [f"No analysis at {d['place']}: the initialization check can't run."]
    a, s = d["analysis"], d.get("station_report") or {}
    out = [f"Initialization check at {d['place']} for {d['valid_utc'][5:16]}Z: "
           f"{a['kind'].upper()} {units.render(a.get('t2m_k'), 'temperature')} / dew {units.render(a.get('td2m_k'), 'temperature')}; "
           f"{d['station'].upper()} {units.render(s.get('t2m_k'), 'temperature') if s else '—'}"
           + (f" / dew {units.render(s.get('td2m_k'), 'temperature')} at {s['valid_utc'][11:16]}Z" if s else ""),
           f"flag: off from both by more than {units.render_delta(d['flag_delta_k'], 0, sign=False)}, same direction"]
    out += output.table(["run", "f", "T vs anl", "T vs stn", "Td vs anl", "Td vs stn", "flag"], [
        [r["label"], r["fhour"], units.render_delta(r["t_err_anl_k"]), units.render_delta(r["t_err_stn_k"]),
         units.render_delta(r["td_err_anl_k"]), units.render_delta(r["td_err_stn_k"]), "FLAG" if r["flag"] else ""]
        for r in d["models"]])
    out.append(f"closest to observed now: {d['closest'] or 'none'}")
    return out


def run(place: str, station: str, case_id: str = "scratch", now: datetime | None = None,
        getter=grib.http_get) -> tuple[int, str]:
    now = now or datetime.now(timezone.utc)
    data, gaps = gather(place, station, now, getter)
    rec = output.Record(COMMAND, "RTMA/URMA analysis, IEM ASOS, HRRR and RRFS at native hours",
                        datetime.now(timezone.utc), data, runmeta.current(),
                        model_run_utc=_utc(data["valid_utc"]) if data.get("valid_utc") else None, gaps=gaps)
    _, text = output.emit(rec, case_id, lines_for(data))
    return (0 if not gaps else 1), text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb initcheck")
    ap.add_argument("--place", "--point", dest="place", default="krdu")
    ap.add_argument("--station", default="krdu")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--case", default=None)
    ap.add_argument("--night", default=None, help="with --apply: the K-ville night (default: today, Eastern)")
    a = ap.parse_args(argv)
    if a.apply:   # level 4.1: the 9:45 pm check, code-only (bb/nightcheck.py, JC-102); seats are refused it
        return apply_main(a.night)
    for k in (a.place, a.station):
        try:
            config.place(k)
        except KeyError as e:
            print(f"bb initcheck: {e.args[0] if e.args else e}", file=sys.stderr)
            return 2
    case = a.case or os.environ.get("BLUEBIRD_CASE") or "scratch"
    try:
        code, text = run(a.place, a.station, case)
    except (ValueError, output.OutputError, OSError) as e:
        print(f"bb initcheck: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return code


def apply_main(night_text: str | None) -> int:   # pragma: no cover - network
    import copy
    import json
    from zoneinfo import ZoneInfo
    from bb import btnbm, nightcheck
    now = datetime.now(timezone.utc)
    night = (datetime.fromisoformat(night_text).date() if night_text
             else now.astimezone(ZoneInfo(nightcheck.TZ)).date())
    out = {"night": night.isoformat(), "gaps": []}
    try:
        rows = nightcheck.fetch_rows(night, now)
    except OSError as e:
        rows, out["gaps"] = [], [f"KRDU reports: {e}"]
    out["obs_low_k"] = nightcheck.obs_low(rows, night)
    cfg = copy.deepcopy(config.load("backtest"))
    cfg["nbm"]["issuances"] = ["21:34"]
    nbm = btnbm.night_rows(night, cfg=cfg)
    e = nightcheck.e_now(rows, nbm, night)
    out["init_error_persist"] = None if e is None else nightcheck.corrected(nbm, night, e)
    if e is None:
        out["gaps"].append("no KRDU report near 21:00 or no 21:34 NBM mean")
    print(json.dumps(out, indent=1))
    return 1 if out["gaps"] else 0


if __name__ == "__main__":
    sys.exit(main())
