"""`bb pull --full --case <id>`: one data pull for the whole desk (level 3.3; Product Document
sections 10, 17 and 25 "One data pull per case"; Chief charter step 5).

For the framed events in `cases/<id>/question.json`:
- temperature events: GEFS, ECMWF ENS and GEPS members at each event's own point over the union
  of that point's event windows (bb.ens, native steps only);
- every event: NBM window percentiles at its point (bb.nbmwin), the window that fits the event
  under bb.baseline's slack rules going to `baseline_inputs.json`;
- snow and ice events: WPC's probability at an equal threshold over a fitting 24-hour period
  (bb.wpc), which `bb baseline` uses for those kinds (section 12 step 5);
- snow events: the GEFS members' window snowfall (bb.snowens, JC-85), out to the 240 h reach;
- snow and temperature events: the history-based starting number (bb.history, JC-86).

Writes one record per source to the case's data folder (`bb pull --full`), and the run's
`baseline_inputs.json` in the shape `bb baseline` reads, so the next step is simply
`bb baseline --case <id> --run RUN`. Each failing source is a gap; the pull always finishes.

    bb pull --full --case <id> --run RUN [--playbook NAME]

Exit 0 complete, 1 with gaps, 2 refused.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import baseline as bbbase  # noqa: E402
from bb import case as bbcase  # noqa: E402
from bb import cards, config, engine, ens, events, grib, icelive, nbmthunder, nbmwin, net, omline, output, point, quickpull, runmeta, snowens, snowfamilies, townlive, wpc, yrlive  # noqa: E402
from bb import history as bbhist  # noqa: E402
from bb.output import atomic_write  # noqa: E402

COMMAND = "bb pull --full"
TEMP = ("temp_min", "temp_max")


def _key(ev: events.Event) -> str:
    return f"{ev.lat:.4f},{ev.lon:.4f}"


def ecmwf_max_messages() -> int | None:
    """"""
    budget = config.load("snapshot")["full"].get("ecmwf_budget_s")
    if not budget:
        return None
    rate = float(config.load("http")["hosts"]["ecmwf-s3"]["rate_per_s"])
    return int(rate * float(budget))


LATE = "still downloading at the deadline; left out (briefing partial)"
SOURCES = ("gefs", "ecmwf", "geps")
ICE_S = 300                                       # a town's ice question downloads for about 4 minutes: not started later than this before the deadline
OUT_OF_RANGE = "no available cycle reaches"


def failed_sources(got: list[dict], gaps: list[str]) -> list[str]:
    """Ensemble sources that failed outright at one point"""
    ok = {raw.get("source") for raw in got if raw.get("inst")}
    out = []
    for src in SOURCES:
        mine = [g for g in gaps if g.startswith(f"{src}:")]
        if src in ok or any(g.endswith(LATE) or OUT_OF_RANGE in g for g in mine):
            continue
        out.append(src)
    return out


def family_entries(ev: events.Event, now: datetime) -> tuple[dict, list[str]]:
    """The ECMWF and Canadian ensembles' snow at the event's point (bb.snowfamilies; network)."""
    return snowfamilies.event_entries(ev, now)


def nbm_snow_rows(ev: events.Event, now: datetime) -> list[dict]:
    """The Blend's daily snow chances (1 in, 4 in per 6 h) at the event's point, newest runs out by now."""
    from bb import tripnbm
    from zoneinfo import ZoneInfo
    issued = now.astimezone(ZoneInfo("America/New_York")).date()
    return tripnbm.issuance_rows(issued, pts={"ev": (ev.lat, ev.lon)}, cycles=tripnbm.refresh_cycles(now))


def nbm_snow_entry(ev: events.Event, rows: list[dict], tz: str = "America/New_York") -> dict:
    from zoneinfo import ZoneInfo
    z = ZoneInfo(tz)
    first, last = ev.start.astimezone(z).date().isoformat(), (ev.end - timedelta(seconds=1)).astimezone(z).date().isoformat()
    days: dict[str, dict] = {}
    cyc = None
    for r in rows:
        if r.get("hazard") not in ("snow_lo", "snow_hi") or not (first <= str(r.get("date")) <= last):
            continue
        d = days.setdefault(r["date"], {"date": r["date"]})
        d["p_1in" if r["hazard"] == "snow_lo" else "p_4in"] = r["p"]
        cyc = cyc or r.get("cycle")
    return {"cycle": cyc, "days": [days[k] for k in sorted(days)],
            "product": "NBM: each day's chance of 1 in (and 4 in) of snow within a 6-hour stretch"}


def members_for(lat: float, lon: float, start: datetime, end: datetime, now: datetime,
                getter=grib.http_get, deadline: float | None = None) -> tuple[list[dict], list[str]]:
    """Ensemble pulls at one point, the three sources in parallel; each failure is a gap.

    `deadline` (time.monotonic()): a source not finished by then is a gap ending in LATE; its
    download thread is abandoned (main() exits the process without waiting for it)."""
    place = {"lat": lat, "lon": lon, "tz": "UTC", "name": f"{lat:.3f},{lon:.3f}"}

    def one(src: str) -> tuple[dict | None, list[str]]:
        try:
            if src == "geps":
                raw = ens.pull_geps(place, start, end, getter=lambda u, r=None: omline.get(
                    u, r, weight=ens._src("geps")["weight"]))
                return raw, [raw["gap"]] if raw.get("gap") else []
            init = ens.plan_cycle(src, now, end, exists=point.idx_exists)
            if init is None:
                return None, [f"{src}: no available cycle reaches {end:%Y-%m-%dT%H}Z"]
            cap = ecmwf_max_messages() if src == "ecmwf" else None
            raw = ens.pull_grib(src, init, start, end, place, getter=getter, max_messages=cap, now=now,
                                 maxima=True)          # 4.4a F3: highs from period maxima
            g = []
            if raw.get("members_kept", 0) < raw.get("members_available", 0):
                g.append(f"{src}: thinned to {raw['members_kept']} of {raw['members_available']} members "
                         f"to fit the time budget")
            return raw, g
        except Exception as e:  # noqa: BLE001 - one source must not stop the pull
            return None, [f"{src}: {type(e).__name__}: {e}"[:160]]

    out, gaps = [], []
    pool = ThreadPoolExecutor(max_workers=3)
    futs = {src: pool.submit(one, src) for src in ("gefs", "ecmwf", "geps")}
    timeout = None if deadline is None else max(0.0, deadline - time.monotonic())
    wait(list(futs.values()), timeout=timeout)
    pool.shutdown(wait=False, cancel_futures=True)
    for src, f in futs.items():
        if not f.done():
            gaps.append(f"{src}: {LATE}")
            continue
        raw, g = f.result()
        gaps += g
        if raw is not None:
            raw.pop("period_min", None)
            out.append(raw)
    return out, gaps


def nbm_entry(ev: events.Event, rows: list[dict]) -> dict | None:
    _, w, _ = quickpull.nbm_odds(ev, rows)
    return None if w is None else {k: w[k] for k in ("product", "cycle_utc", "start_utc", "end_utc", "pcts")}


def town_blend(parsed: dict, points: dict, near: dict, now: datetime, getter) -> tuple[dict, list[str]]:
    """{point: the Blend's day windows} for the town temperature curve (level D2), read past the usual three days only where an event needs it."""
    evs = townlive.needs_blend(list(parsed.values()))
    keys = {_key(ev) for ev in evs}
    if not keys:
        return {}, []
    reach = near.get("cycle_utc") and datetime.fromisoformat(near["cycle_utc"].replace("Z", "+00:00")) + timedelta(hours=int(config.load("snapshot")["nbm"]["fhour_max"]))
    if reach and max(ev.end for ev in evs) <= reach - timedelta(hours=6):
        return {k: near["by_place"].get(k, []) for k in keys}, []
    try:
        cfg = config.load("snapshot")["nbm"] | {"fhour_max": int(townlive.cfg()["blend_h"]), "kinds": ["temp_min", "temp_max"], "percentiles": [10, 50, 90]}
        far = nbmwin.pull([{"id": k, "lat": points[k]["lat"], "lon": points[k]["lon"]} for k in sorted(keys)], now, getter=getter, cfg=cfg)
    except Exception as x:  # noqa: BLE001 - the number then stays as it was
        return {}, [f"town temperature curve: the Blend: {type(x).__name__}: {x}"[:140]]
    return far["by_place"], [f"town temperature curve: {g}" for g in far["gaps"]]


def members_end(ev: events.Event, recs: list[dict], ev_json: dict) -> datetime | None:
    """The last local midnight the temperature members reach, when a whole day or more of the window lies past it; else None. None too
    when they cover less than a day of it: past years alone are then no worse."""
    if not config.load("events").get("snow_members", {}).get("split", True):
        return None
    last = max((datetime.fromisoformat(t.replace("Z", "+00:00")) for m in recs for v in (m.get("inst") or {}).values() for t in v), default=None)
    if last is None:
        return None
    tz = ZoneInfo((ev_json.get("window") or {}).get("tz") or "America/New_York")
    cut = last.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    return cut if ev.end - cut >= timedelta(days=1) and cut - ev.start >= timedelta(days=1) else None


def pull(case_id: str, run: str, now: datetime | None = None, getter=grib.http_get,
         session: net.Session | None = None, members_fn=None,
         deadline_s: float | None = None, snow_fn=None, history_fn=None, families_fn=None, nbm_snow_fn=None,
         thunder_fn=None, beside_fn=None) -> tuple[dict, list[str], list[str]]:
    now = now or datetime.now(timezone.utc)
    fcfg = config.load("snapshot")["full"]
    deadline_s = float(fcfg.get("deadline_s") or 0) if deadline_s is None else deadline_s
    deadline = (time.monotonic() + deadline_s - float(fcfg.get("reserve_s") or 0)) if deadline_s else None
    from bb import route
    route.settle_case(case_id, now=now)        # a drive's number is counted at its likeliest stop
    q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    gaps: list[str] = []
    partial_why: list[str] = []
    parsed: dict[str, events.Event] = {}
    for e in q["events"]:
        try:
            parsed[e["id"]] = events.parse(e)
        except events.EventError as x:
            gaps.append(str(x))
    points: dict[str, dict] = {}
    for ev in parsed.values():
        p = points.setdefault(_key(ev), {"id": _key(ev).replace(",", "_").replace(".", "p").replace("-", "m"),
                                         "lat": ev.lat, "lon": ev.lon, "temp": None})
        if ev.kind in TEMP:
            s, e = p["temp"] or (ev.start, ev.end)
            p["temp"] = (min(s, ev.start), max(e, ev.end))
    refs: list[str] = []
    members: list[dict] = []
    for key, p in points.items():
        if p["temp"] is None:
            continue
        s, e = p["temp"]
        if members_fn is not None:
            got, g = members_fn(p["lat"], p["lon"], s, e, now, getter)
        else:
            got, g = members_for(p["lat"], p["lon"], s, e, now, getter, deadline=deadline)
        gaps += [f"{key} {x}" for x in g]
        partial_why += [f"{key} {src}: failed (no members)" for src in failed_sources(got, g)]
        for raw in got:
            raw["point"] = key
        members += got
    try:
        nbm = nbmwin.pull([{"id": k, "lat": p["lat"], "lon": p["lon"]} for k, p in points.items()], now, getter=getter)
    except Exception as x:  # noqa: BLE001
        nbm = {"by_place": {}, "gaps": [f"nbm: {type(x).__name__}: {x}"[:140]]}
    gaps += nbm["gaps"]
    if not nbm.get("cycle_utc"):
        partial_why.append("nbm: failed (no cycle)")
    town_rows, g = town_blend(parsed, points, nbm, now, getter)
    gaps += g
    wpc_by_point: dict[str, dict] = {}
    blobs: dict = {}
    for key, p in points.items():
        if any(ev.kind in quickpull.WPC_KIND and _key(ev) == key for ev in parsed.values()):
            r = wpc.point(p["lat"], p["lon"], now, session, blobs=blobs)
            gaps += [f"{key} {x}" for x in r.pop("gaps")]
            wpc_by_point[key] = r
    snow: dict[str, dict] = {}
    if config.load("events").get("snow_members", {}).get("enabled"):
        for eid, ev in parsed.items():
            if ev.kind not in ("snow_total", "precip_total"):
                continue
            try:
                tz = next((e.get("window", {}).get("tz") for e in q["events"] if e["id"] == eid), None)
                entry, g = (None if snow_fn else snowfamilies.begun_gefs_entry(ev, now)) or (None, [])
                if entry is None:           # not begun yet (or the copy failed): NOAA's own member files
                    entry, g2 = (snow_fn or snowens.event_entry)(ev, now, tz=tz or "America/New_York")
                    g = g + g2
            except Exception as x:  # noqa: BLE001 - a failed snow pull is a gap, not a stop
                entry, g = None, [f"gefs snow: {type(x).__name__}: {x}"[:140]]
            gaps += [f"{eid} {x}" for x in g]
            if entry:
                snow[eid] = entry
    families: dict[str, dict] = {}
    if config.load("events").get("snow_families", {}).get("enabled"):
        for eid, ev in parsed.items():
            if ev.kind not in ("snow_total", "precip_total", "gust_max"):
                continue
            try:
                ents, g = (families_fn or family_entries)(ev, now)
            except Exception as x:  # noqa: BLE001 - a failed family pull is a gap, not a stop
                ents, g = {}, [f"snow families: {type(x).__name__}: {x}"[:140]]
            gaps += [f"{eid} {x}" for x in g]
            if ents:
                families[eid] = ents
    nbm_snow: dict[str, dict] = {}
    if config.load("events").get("nbm_snow", {}).get("enabled"):
        by_pt: dict[str, list] = {}
        for eid, ev in parsed.items():
            if ev.kind != "snow_total":
                continue
            key = _key(ev)
            try:
                if key not in by_pt:
                    by_pt[key] = (nbm_snow_fn or nbm_snow_rows)(ev, now)
                nbm_snow[eid] = nbm_snow_entry(ev, by_pt[key])
            except Exception as x:  # noqa: BLE001 - a failed NBM snow pull is a gap, not a stop
                gaps.append(f"{eid} nbm snow: {type(x).__name__}: {x}"[:140])
                continue
            if not nbm_snow[eid]["days"]:
                gaps.append(f"{eid} nbm snow: the Blend's snow chances only reach about 2 days ahead; "
                            "the window starts after that")
                nbm_snow.pop(eid)
    hist: dict[str, dict] = {}
    if config.load("events").get("history", {}).get("enabled"):
        by_id = {e["id"]: e for e in q["events"]}
        for eid, ev in parsed.items():
            if ev.kind not in bbhist.KINDS:
                continue
            entry, g = (history_fn or bbhist.event_entry)(by_id[eid], ev)
            gaps += [f"{eid} {x}" for x in g]
            if entry:
                hist[eid] = entry
            cut = (snow.get(eid) or {}).get("split_end_utc")
            if cut:                  # JC-89: past years for the part of the window past the members
                rest = dataclasses.replace(ev, start=datetime.fromisoformat(cut.replace("Z", "+00:00")))
                r, g = (history_fn or bbhist.event_entry)(by_id[eid], rest)
                gaps += [f"{eid} rest of window: {x}" for x in g]
                if r:
                    snow[eid]["history_rest"] = {k: r.get(k) for k in ("p", "years", "hits", "local_days")}
            elif ev.kind in TEMP and (cut := members_end(ev, [m for m in members if m["point"] == _key(ev)], by_id[eid])):
                r, g = (history_fn or bbhist.event_entry)(by_id[eid], dataclasses.replace(ev, start=cut))      # JC-FX-9: the same for a low or a high
                gaps += [f"{eid} members cover the window only to {cut:%Y-%m-%dT%H}Z; past years cover the rest"] + [f"{eid} rest of window: {x}" for x in g]
                if r:
                    snow[eid] = {"split_end_utc": cards.utc_text(cut), "history_rest": {k: r.get(k) for k in ("p", "years", "hits", "local_days")}}
    partial_why = [g for g in gaps if g.endswith(LATE)] + partial_why
    inputs: dict = {"members": [], "nbm": {}, "wpc": {}, "snow": snow, "snow_families": families, "nbm_snow": nbm_snow,
                    "history": hist,
                    "partial": bool(partial_why), "partial_reasons": partial_why}
    for eid, ev in parsed.items():
        key = _key(ev)
        if ev.kind in TEMP:
            inputs["members"] += [m for m in members if m["point"] == key and m not in inputs["members"]]
        if ev.kind == "thunder":                     # step 4 W1: NBM's thunder chance over the window
            try:
                entry, g = (thunder_fn or nbmthunder.event_entry)(ev, now)
            except Exception as x:  # noqa: BLE001 - a failed source is a gap, not a stop
                entry, g = None, [f"thunder: {type(x).__name__}: {x}"[:140]]
            gaps += [f"{eid} {x}" for x in g]
        else:
            entry = nbm_entry(ev, nbm["by_place"].get(key, []))
        if entry:
            inputs["nbm"][eid] = entry
        day = yrlive.nbm_day_entry(ev, nbm["by_place"].get(key, []))   # the fitted blend's NBM input (4.4a)
        if key in town_rows and ev.kind in TEMP:                       # level D2: a town's own height and valley (bb.townlive)
            try:
                recs = [m for m in members if m["point"] == key]
                more = townlive.more_members(ev, recs, now, getter) if members_fn is None else []
                town, why = townlive.temp_entry(ev, [x for m in recs + more for x in events.from_ens(m)], town_rows[key], now=now)
            except Exception as x:  # noqa: BLE001 - the number then stays as it was
                town, why = None, f"town temperature curve: {type(x).__name__}: {x}"[:140]
            gaps += [f"{eid} {why}"] if why else []
            day = (day or {}) | {"town": town} if town else day
        if ev.kind == "precip_total" and (code := engine.rain(ev, now)):
            day = (day or {}) | {"engine": code}
            gaps += [f"{eid} trained code: {code['why']}; the plain Blend stands in"] if code.get("why") else []
        if ev.kind == "ice_total":                                     # level D2 part 3 (bb.icelive)
            try:
                ice, why = icelive.entry(ev, now) if deadline is None or time.monotonic() < deadline - ICE_S else (None, "freezing rain from the ensembles: skipped, out of time")
            except Exception as x:  # noqa: BLE001 - the number then stays as it was
                ice, why = None, f"freezing rain from the ensembles: {type(x).__name__}: {x}"[:140]
            gaps += [f"{eid} {why}"] if why else []
            day = {"ice": ice} if ice else day
        if day:
            inputs.setdefault("nbm_day", {})[eid] = day
        if ev.kind in quickpull.WPC_KIND:
            p, src, why = quickpull.wpc_odds(ev, wpc_by_point.get(key, {}))
            if p is not None:
                inputs["wpc"][eid] = src | {"p": p}
            else:
                gaps += [f"{eid} {w}" for w in why]
    for eid in families:
        if deadline is not None and time.monotonic() > deadline:
            gaps.append("WeatherNext: skipped, out of time")
            break
        try:
            side, g = (beside_fn or snowfamilies.beside_entries)(parsed[eid], now)
        except Exception as x:  # noqa: BLE001 - a failed pull is a gap, not a stop
            side, g = {}, [f"WeatherNext: {type(x).__name__}: {x}"[:140]]
        gaps += [f"{eid} {x}" for x in g]
        if side:
            inputs.setdefault("snow_beside", {})[eid] = side
    data = {"case": case_id, "run": run, "points": list(points), "pulled_utc": cards.utc_text(now),
            "nbm_cycle_utc": nbm.get("cycle_utc"), "sources": sorted({m["source"] for m in members})}
    return inputs | {"summary": data}, gaps, refs


def _kind(e: dict) -> str | None:
    try:
        return events.parse(e).kind
    except events.EventError:
        return None


def run(case_id: str, run_id: str, playbook: str | None = None, **kw) -> tuple[int, str]:
    q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    if playbook and playbook != q["playbook"]:
        raise ValueError(f"playbook {playbook!r} differs from the question's {q['playbook']!r}")
    rdir = bbcase.run_dir(case_id, run_id)
    path = rdir / "baseline_inputs.json"
    if path.exists():
        raise bbcase.CaseError(f"baseline inputs already written: {path}")
    res, gaps, _ = pull(case_id, run_id, **kw)
    summary = res.pop("summary")
    atomic_write(path, (json.dumps(res) + "\n").encode())
    newest = max((datetime.fromisoformat(m["init_utc"].replace("Z", "+00:00")) for m in res["members"]
                  if m.get("init_utc")), default=None)
    rec = output.Record(COMMAND, "GEFS, ECMWF ENS, GEPS members; NBM qmd windows; WPC PWPF",
                        datetime.now(timezone.utc),
                        summary | {"members": [{k: m[k] for k in ("source", "init_utc", "point") if k in m}
                                               | {"n": len(m.get("inst", {}))} for m in res["members"]],
                                   "nbm": res["nbm"], "wpc": res["wpc"], "snow": res.get("snow", {}),
                                   "history": res.get("history", {})},
                        runmeta.current(run_id), model_run_utc=newest, gaps=gaps)
    lines = ([f"PARTIAL: {'; '.join(res.get('partial_reasons') or [])}; label the briefing partial"]
             if res.get("partial") else [])
    temp_events = any(_kind(e) in TEMP for e in q["events"])
    members_txt = (f"{len(res['members'])} member sources" if temp_events
                   else "temperature members not needed (no temperature events)")
    lines += [f"bb pull --full for {case_id}: {members_txt}, "
             f"{len(res['nbm'])} NBM windows, {len(res['wpc'])} WPC rows, "
             f"{len(res.get('snow', {}))} GEFS snow events; {len(gaps)} gaps",
             f"baseline inputs: {path.relative_to(bbcase.cases_root().parent)}",
             f"next: bb baseline --case {case_id} --run {run_id}"]
    lines += [f"  gap: {g[:150]}" for g in gaps[:8]]
    if gaps and not res.get("partial"):
        lines += ["  (gaps are listed for the briefing's sources; the pull finished and nothing that "
                  "feeds the number failed)"]
    _, text = output.emit(rec, case_id, lines)
    # Exit 1 only when the briefing must be labelled partial (JC-59); listed gaps alone (an event
    # past a source's reach, no WPC period that fits) are normal and exit 0 (level 3.5 run fixes).
    return (1 if res.get("partial") else 0), text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb pull --full")
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--playbook", default=None)
    a = ap.parse_args(argv)
    try:
        code, text = run(a.case, a.run, a.playbook)
    except (bbcase.CaseError, output.OutputError, OSError, ValueError, KeyError) as e:
        print(f"bb pull --full: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    sys.stdout.flush()
    inputs = json.loads((bbcase.run_dir(a.case, a.run) / "baseline_inputs.json").read_text())
    if inputs.get("partial"):
        os._exit(code)          # don't wait for an abandoned download thread
    return code


if __name__ == "__main__":
    sys.exit(main())
