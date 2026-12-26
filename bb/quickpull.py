"""`bb pull --quick`: what the quick take reads (level 3.3; Product Document section 17,
Chief charter step 3).

For each framed event in `cases/<id>/question.json`:
1. the newest snapshot of the nearest snapshot place within `quick.match_km` (bb.snapshot);
2. a fresh NWS forecast and alerts for that place (or for the event's own point when no snapshot
   place is near), at most `quick.max_calls` api.weather.gov calls in all, inside a
   `quick.budget_s` wall-clock budget: past it, the snapshot's copy stands and a gap says so;
3. the event's odds from the snapshot's own numbers: an NBM window (temperature min/max, gust
   max) or a WPC period (snow, ice) that lies inside the event window under bb.baseline's slack
   rules, read at the event's own threshold (NBM) or at a WPC threshold equal to it. Otherwise no
   number, and the gap says why: the desk's `bb pull --full` and `bb baseline` compute it.

Saves one record (`bb pull --quick`) in the case's data folder; the quick take cites its fields
as `{{ref:<ref>.events.<i>.p|pctword}}`. Numbers are SI; nothing is interpolated.

    bb pull --quick --case <id>      (or: python -m bb.quickpull --case <id>)

Exit 0 when every event has a number, 1 when some have gaps, 2 when refused.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import baseline as bbbase  # noqa: E402
from bb import case as bbcase  # noqa: E402
from bb import history as bbhist  # noqa: E402
from bb import answers, askextra, cards, config, engine, events, nbmthunder, net, nwsapi, output, runmeta, snapshot, snowfamilies, townwind  # noqa: E402

COMMAND = "bb pull --quick"
WPC_KIND = {"snow_total": "snow", "ice_total": "ice"}


def _cfg() -> dict:
    return config.load("snapshot")["quick"]


def km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def nearest_place(lat: float, lon: float, max_km: float) -> tuple[dict | None, float | None]:
    best, best_d = None, None
    for p in snapshot.places():
        d = km(lat, lon, p["lat"], p["lon"])
        if d <= max_km and (best_d is None or d < best_d):
            best, best_d = p, d
    return best, best_d


def nbm_odds(ev: events.Event, rows: list[dict]) -> tuple[float | None, dict | None, list[str]]:
    """The first NBM window of the event's kind that fits the event window (bb.baseline.p_nbm)."""
    why = []
    for w in rows:
        if w["kind"] != ev.kind:
            continue
        p, gap = bbbase.p_nbm(w, ev)
        if p is not None:
            return round(p, 3), w, []
        why.append(gap)
    return None, None, (why[:1] or [f"nbm: no {ev.kind} window in the snapshot"])


def wpc_odds(ev: events.Event, wpc: dict) -> tuple[float | None, dict | None, list[str]]:
    kind = WPC_KIND[ev.kind]
    cfg = config.load("events")
    slack = float(cfg["nbm_window_slack_s"])
    extend = float(cfg.get("nbm_window_extend_s", slack))
    for per in wpc.get("periods") or []:
        ds = (bbbase._t(per["start_utc"]) - ev.start).total_seconds()
        de = (ev.end - bbbase._t(per["end_utc"])).total_seconds()
        if not (-extend <= ds <= slack and -extend <= de <= slack):
            continue
        for r in per.get(kind) or []:
            if abs(r["threshold_m"] - ev.threshold) < 1e-4 and ev.op in (">=", ">"):
                return r["p"], {"product": f"WPC PWPF {wpc['cycle_utc']} {kind}", "start_utc": per["start_utc"],
                                "end_utc": per["end_utc"], "label_in": r["label_in"]}, []
        have = ", ".join(r["label_in"] + " in" for r in per.get(kind) or [])
        return None, None, [f"wpc: no {kind} threshold equal to the event's (WPC has {have})"]
    ends = [bbbase._t(per["end_utc"]) for per in wpc.get("periods") or []]
    if ends and ev.start >= max(ends):
        return None, None, [f"wpc: its snow and ice odds only reach {max(ends):%a %d %b %H}Z (about 3 days ahead); "
                            "the window starts after that"]
    return None, None, ["wpc: no 24-hour period fits the event window"]


def _parse_utc(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def official_for(ev: events.Event, fc: dict | None, alerts: list | None, afd: dict | None) -> dict:
    """The NWS periods that overlap the event window, alerts, and the AFD's key messages."""
    periods = []
    for x in (fc or {}).get("periods") or []:
        s, e = _parse_utc(x["start"]), _parse_utc(x["end"])
        if s and e and s < ev.end and e > ev.start:
            periods.append(x)
    return {"periods": periods, "alerts": alerts or [], "key_messages": (afd or {}).get("key_messages", []),
            "afd_issued": (afd or {}).get("issued"), "forecast_updated": (fc or {}).get("updated")}


BLEND_KINDS = ("snow_total", "precip_total")


def ensemble_blend(ev, now: datetime, families_fn=None, keep_going=None) -> tuple[dict | None, list[str]]:
    """The three-ensemble average the full briefing starts from (JC-H8"""
    cfg = config.load("events")
    if not (cfg.get("snow_families", {}).get("enabled") and cfg["snow_families"].get("blend")):
        return None, []
    fn = families_fn or (lambda e, t: snowfamilies.event_entries(e, t, families=snowfamilies.QUICK_FAMILIES,
                                                                 keep_going=keep_going))
    entries, gaps = fn(ev, now)
    votes = {cfg["centres"].get(k, k): float(v["p"]) for k, v in entries.items() if v.get("p") is not None}
    if len(votes) < 2:
        return None, gaps + [f"ensemble blend: {len(votes)} of 3 ensembles reached the window, no blend"]
    return {"p": sum(votes.values()) / len(votes), "votes": votes,
            "members": {cfg["centres"].get(k, k): v["n"] for k, v in entries.items()},
            "amounts": {cfg["centres"].get(k, k): {q: v[f"total_{q}_m"] for q in ("p10", "p50", "p90")} for k, v in entries.items()
                        if ev.kind != "gust_max" and v.get("total_p50_m") is not None},
            "init_utc": {cfg["centres"].get(k, k): v["init_utc"] for k, v in entries.items()},
            "product": "average of the ensembles' member shares, one equal vote each (as the full briefing "
                       "starts); untested against past storms; American vote from Open-Meteo's GEFS copy"}, gaps


def quick(case_id: str, now: datetime | None = None, session: net.Session | None = None,
          clock=time.monotonic, history_fn=None, families_fn=None, thunder_fn=None, beside_fn=None, extra_fn=None, town_fn=None) -> tuple[dict, list[str]]:
    cfg = _cfg()
    history_on = bool(config.load("events").get("history", {}).get("enabled"))
    now = now or datetime.now(timezone.utc)
    t0 = clock()
    from bb import route
    try:                                       # a drive is counted at its likeliest stop; a few quick requests, no model pull
        route.settle_case(case_id, now=now, share_fn=lambda *_: None, limit_s=float(cfg["budget_s"]) / 4)
    except (bbcase.CaseError, OSError, ValueError):
        pass
    q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    calls = {"n": 0}
    gaps: list[str] = []
    fresh: dict[str, dict] = {}

    def budget_left() -> bool:
        return calls["n"] < int(cfg["max_calls"]) and clock() - t0 < float(cfg["budget_s"])

    def refresh(key: str, lat: float, lon: float, forecast_url: str | None) -> dict:
        """Fresh forecast and alerts for one place, once, within the call budget."""
        if key in fresh:
            return fresh[key]
        out: dict = {"forecast": None, "alerts": None, "afd": None}
        try:
            if forecast_url is None and budget_left():
                calls["n"] += 1
                pts = nwsapi.points(lat, lon, session)
                forecast_url = pts["forecast_url"]
            if forecast_url and budget_left():
                calls["n"] += 1
                out["forecast"] = nwsapi.forecast(forecast_url, session)
            if budget_left():
                calls["n"] += 1
                out["alerts"] = nwsapi.alerts(lat, lon, session)
        except (nwsapi.NwsError, OSError, net.HostNotAllowed) as e:
            gaps.append(f"fresh nws {key}: {e}"[:140])
        fresh[key] = out
        return out

    rows = []
    try:
        plan_qs = answers._active_questions(q.get("plan_id"), None)
    except Exception:  # noqa: BLE001 - no plans: nothing to quote
        plan_qs = []
    for ev_json in q["events"]:
        row: dict = {"event": ev_json["id"], "wording": ev_json["wording"], "p": None, "basis": None,
                     "label": bbbase.LABEL, "source": None, "snapshot": None, "gaps": []}
        try:
            ev = events.parse(ev_json)
        except events.EventError as e:
            row["gaps"].append(str(e))
            rows.append(row)
            continue
        place, dist = nearest_place(ev.lat, ev.lon, float(cfg["match_km"]))
        try:
            ans = answers.quoted(ev_json, now, qs=plan_qs)
        except Exception as x:  # noqa: BLE001 - no record: the quick take computes its own
            ans = None
            row["gaps"].append(f"answer record: {type(x).__name__}"[:140])
        if ans:
            row |= {"p": ans["p"], "basis": "answer", "answer": ans,
                    "source": {"product": f"the trip's current answer ({ans['depth']}, {ans['answer_id']})",
                               "issued_utc": ans["issued_utc"]}}
        snap = None
        if place is not None:
            path = snapshot.latest(place["id"])
            if path is not None:
                snap = json.loads(path.read_text())
                age = snapshot.age_s(snap, now)
                row["snapshot"] = {"place": place["id"], "km": round(dist, 1), "age_s": round(age),
                                   "path": str(path.relative_to(config.ROOT))}
                if age > float(config.load("snapshot")["stale_after_s"]):
                    row["gaps"].append(f"snapshot {place['id']} is {round(age / 3600)} h old: odds not used")
                    snap = None
            else:
                row["gaps"].append(f"no snapshot yet for {place['id']}")
        else:
            row["gaps"].append(f"no snapshot place within {cfg['match_km']} km of {ev.place}")
        if ev.kind == "thunder" and not ans:
            # step 4 W1: a storm chance is not in the snapshot; its few NBM windows are read fresh
            try:
                t, why = (thunder_fn or nbmthunder.event_entry)(ev, now)
            except Exception as x:  # noqa: BLE001 - a failed source is a gap
                t, why = None, [f"thunder: {type(x).__name__}: {x}"[:140]]
            row["gaps"] += why
            if t:
                row |= {"p": t["p"], "basis": "nbm", "label": t["label"],
                        "source": {k: t[k] for k in ("product", "start_utc", "end_utc")}}
        elif snap is not None and not ans:
            if ev.kind in WPC_KIND:
                p, src, why = wpc_odds(ev, snap.get("wpc") or {})
            else:
                p, src, why = nbm_odds(ev, snap.get("nbm") or [])
            row["gaps"] += why
            if p is not None:
                row |= {"p": p, "basis": "wpc" if ev.kind in WPC_KIND else "nbm",
                        "source": {k: src[k] for k in ("product", "start_utc", "end_utc") if k in src}}
        if ev.kind == "gust_max" and not ans:
            # JC-FL-4: at an inland town, tomorrow's 45 mph question gets the tested chance the watch shows, not the Blend's (too low there)
            try:
                t = (town_fn or townwind.event)(ev, now)
            except Exception as x:  # noqa: BLE001 - a failed source is a gap
                t = None
                row["gaps"].append(f"town wind: {type(x).__name__}: {x}"[:140])
            if t:
                row |= {"p": t["p"], "basis": "town_wind", "label": "an open spot near the town, as an airport's gauge is; tested on 454 towns",
                        "source": {"product": "nearby inland airports' Blend chances and the Weather Service's gust forecast"}}
        coded = None
        if not ans and budget_left():                 # the forecasting engine, where the full briefing would start from it too (config/engine.yaml; off: asks nothing)
            try:
                coded = engine.quick(ev, now)
            except Exception as x:  # noqa: BLE001 - the numbers above stand
                row["gaps"].append(f"trained code: {type(x).__name__}"[:140])
        if coded and coded["p"] is not None:
            row |= {"p": coded["p"], "basis": "engine", "label": "Bluebird's own code, the number the full briefing starts from",
                    "source": {"product": "Bluebird's forecasting engine", "made_utc": coded["made"]}}
        elif coded:
            row["gaps"].append(f"trained code: {coded['why']}")
        plain = coded and (coded["p"] is not None or ev.kind == "precip_total" and row["p"] is not None)      # its number, or the plain Blend in its place, as in the briefing
        if ev.kind in BLEND_KINDS and not ans and not plain and (row["p"] is None or budget_left()):
            try:
                b, why = ensemble_blend(ev, now, families_fn,
                                        keep_going=lambda: clock() - t0 < float(cfg["budget_s"]))
            except Exception as x:  # noqa: BLE001 - a failed ensemble pull is a gap
                b, why = None, [f"ensemble blend: {type(x).__name__}: {x}"[:140]]
            row["gaps"] += why
            if b and row["p"] is not None:
                from bb import snowstart
                p_short, basis_short = row["p"], row["basis"]
                row |= {"p": snowstart.combine({"ensembles": b["p"]}, p_short)[0],
                        "basis": f"ensembles+{basis_short}", "p_short": p_short, "p_ensembles": b["p"],
                        "votes": b["votes"], "members": b["members"], "amounts": b.get("amounts") or {}}
            elif b:
                row |= {"p": b["p"], "basis": "ensembles", "votes": b["votes"], "members": b["members"], "amounts": b.get("amounts") or {},
                        "source": {"product": b["product"], "init_utc": b["init_utc"]}}
        if row["p"] is None and ev.kind in bbhist.KINDS and history_on and budget_left():
            # JC-92: the quick take always has a number to cite; when the snapshot has none for
            # the window, past years give one (one ACIS call), labelled as such
            try:
                h, why = (history_fn or bbhist.event_entry)(ev_json, ev)
            except Exception as x:  # noqa: BLE001 - a failed history fetch is a gap
                h, why = None, [f"history: {type(x).__name__}: {x}"[:140]]
            row["gaps"] += why
            if h:
                row |= {"p": h["p"], "basis": "history", "history_years": h["years"],
                        "history_hits": h["hits"], "source": {"product": h["product"]}}
        key = place["id"] if place else f"{ev.lat:.3f},{ev.lon:.3f}"
        fc_url = ((snap or {}).get("nws", {}).get("points") or {}).get("forecast_url")
        fr = refresh(key, ev.lat if place is None else place["lat"], ev.lon if place is None else place["lon"], fc_url)
        nws = (snap or {}).get("nws") or {}
        fc = fr["forecast"] or nws.get("forecast")
        al = fr["alerts"] if fr["alerts"] is not None else nws.get("alerts")
        if fr["forecast"] is None and fc is not None:
            row["gaps"].append("nws forecast: snapshot copy (no fresh fetch)")
        row["official"] = official_for(ev, fc, al, nws.get("afd"))
        rows.append(row)
    for ev_json, row in zip(q["events"], rows):
        left = float(cfg["budget_s"]) - (clock() - t0)
        if not row.get("votes") or left <= 0:
            continue
        try:
            ev = events.parse(ev_json)
            side, why = beside_fn(ev, now) if beside_fn else snowfamilies.beside_entries(ev, now, limit_s=left)
        except Exception as x:  # noqa: BLE001 - it is only a comparison
            side, why = {}, [f"WeatherNext: {type(x).__name__}: {x}"[:140]]
        row["gaps"] += why
        if side:
            row["beside"] = side
    seconds = round(clock() - t0, 1)
    if seconds > float(cfg["budget_s"]):
        gaps.append(f"over the {cfg['budget_s']} s budget ({seconds} s)")
    (extra_fn or askextra.add)(q, rows, now)      # only what the question asks for, so outside the budget above
    data = {"case": case_id, "events": rows, "nws_calls": calls["n"], "seconds": seconds,
            "pulled_utc": cards.utc_text(now)}
    return data, gaps


def run(case_id: str, now: datetime | None = None, session: net.Session | None = None) -> tuple[int, str]:
    data, gaps = quick(case_id, now, session)
    lines = [f"bb pull --quick for {case_id}: {sum(r['p'] is not None for r in data['events'])} of "
             f"{len(data['events'])} events with a number, {data['nws_calls']} NWS calls, {data['seconds']} s"]
    lines += output.table(["event", "p", "basis", "window", "snapshot", "gaps"], [
        [r["event"], "-" if r["p"] is None else r["p"], r["basis"] or "-",
         "-" if not (r["source"] or {}).get("start_utc") else f"{r['source']['start_utc'][5:16]}..{r['source']['end_utc'][5:16]}",
         "-" if not r["snapshot"] else f"{r['snapshot']['place']} {r['snapshot']['age_s'] // 60} min",
         "; ".join(r["gaps"])[:60] or "-"] for r in data["events"]])
    lines.append("cite: {{ref:<ref>.events.<i>.p|pctword}} (i from 0)")
    rec = output.Record(COMMAND, "snapshot (NBM, WPC, NWS) + fresh NWS", now or datetime.now(timezone.utc),
                        data, runmeta.current(), gaps=gaps + [g for r in data["events"] for g in r["gaps"]])
    _, text = output.emit(rec, case_id, lines)
    code = 0 if all(r["p"] is not None for r in data["events"]) else 1
    return code, text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb pull --quick")
    ap.add_argument("--case", required=True)
    a = ap.parse_args(argv)
    try:
        bbcase.case_path(a.case)
        code, text = run(a.case)
    except (bbcase.CaseError, output.OutputError, OSError, ValueError, KeyError) as e:
        print(f"bb pull --quick: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
