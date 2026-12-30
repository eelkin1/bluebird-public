"""`python -m bb.desk`: the live desk's seat rounds, as code (level 3.5 segment 4).

    python -m bb.desk briefs --case C --run R      at baseline: a brief for every staffed seat
    python -m bb.desk provisional --case C --run R round-one moves, provisionally accepted,
                                                   assembled for the Red Team (not the record)
    python -m bb.desk challenge --case C --run R   the Red Team's challenge for the analysts,
                                                   every number removed (Red Team tab)
    python -m bb.desk wn3 --case C --run R         WeatherNext 3's chance for each temperature
                                                   event at a WN3 place, from the cached hourly
                                                   percentiles (station head if it covers the
                                                   window, else the 0.1 degree grid), as a record
                                                   the briefing cites
    python -m bb.desk next --case C --run R ...   the driver: code runs the sequence (bb/desknext.py)
    python -m bb.desk accept --case C --run R [--reject SEAT:CODE=reason ...]
                             [--accept-novel SEAT:CODE=reason ...]
                                                   accept.json for `bb assemble` from each seat's
                                                   latest memo and the Red Team's verdicts

Product Document section 7 (moves, caps, novel moves); Chief tab steps 7-11. Standard library only.
Every command prints one JSON object; exit 0, or 1 when refused.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import assemble as bbasm  # noqa: E402
from bb import brief as bbbrief  # noqa: E402
from bb import case as bbcase  # noqa: E402
from bb import config  # noqa: E402
from bb.output import atomic_write  # noqa: E402

RED = "red-team"
WILD = "wildcard"
CHALLENGE_SEATS = (RED, WILD)     # spawned after round one closes, on the provisional draft
NUM = re.compile(r"[-+]?\d+(?:[.,]\d+)?\s*(?:%|°F|°C|F\b|K\b|h\b|hours?\b|points?\b|kt\b|mph\b)?")


def _cases_root() -> Path:
    return config.ROOT / "cases"


def _rdir(case: str, run: str) -> Path:
    return bbcase.run_dir(case, run, _cases_root())


def _q(case: str) -> dict:
    return json.loads((bbcase.case_path(case, _cases_root()) / "question.json").read_text())


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, (json.dumps(obj, indent=1, sort_keys=True, default=str) + "\n").encode())


def pinned_model(seat: str) -> str | None:
    """The model the seat's agent file pins (frontmatter `model:`)."""
    p = config.ROOT / ".claude" / "agents" / f"{seat}.md"
    if not p.is_file():
        return None
    m = re.search(r"^model:\s*(\S+)\s*$", p.read_text().split("\n---", 1)[0], re.M)
    return m.group(1) if m else None


ALIASES = ("sonnet", "opus", "haiku")


def spawn_model(seat: str, staffed: str | None) -> dict:
    """What the Chief passes as the Agent tool's `model` (level 3.5 run fixes, after question 2).

    A plain alias (sonnet, opus, haiku) is always printed, so every spawn names its model as the
    charter asks. A full model ID that the seat's agent file already pins (the Red Team's
    claude-fable-5-2) prints null with a `pinned` note: the spawn's `fable` alias would pick a
    different Fable version (spike S11), so leaving `model` out is how that pin is honoured."""
    if staffed and staffed not in ALIASES and staffed == pinned_model(seat):
        return {"model": None, "pinned": staffed,
                "model_note": f"leave model out: the agent file pins {staffed} exactly (staff.json agrees)"}
    return {"model": staffed}


def wild_question(case: str, run: str) -> str:
    return (f"Find what nobody wrote down in cases/{case}/runs/{run}/: read the round-one memos in memos/r1/, "
            "accept-provisional.json and assembled-provisional.json, then look at the tails and the other "
            "ways this can go (ice, wind, drizzle, storms, flooding, heat). Hand back up to four S-other "
            "candidates and one reasonable worst case in seat_extra.")


SCOUT = "scout"


def scout_question(case: str, run: str) -> str:
    return ("Sweep for ground truth and expert voices the standard feeds do not carry, for the events, places "
            "and window above: crowd reports of what is falling, road and airport conditions, airline waivers, "
            "power outages, campus notices and named local meteorologists. Grade every item and hand back the "
            "YAML block only.")


def red_question(case: str, run: str) -> str:
    return (f"Challenge the draft in cases/{case}/runs/{run}/: the round-one memos in memos/r1/, "
            "accept-provisional.json and assembled-provisional.json. Give a verdict on every proposed "
            "move in seat_extra.move_verdicts.")


# ---- briefs -------------------------------------------------------------------------------------

def briefs(case: str, run: str) -> dict:
    """At baseline: one brief per staffed seat (the Red Team's question added here)."""
    rdir = _rdir(case, run)
    staff = json.loads((rdir / "staff.json").read_text())
    qpath = bbcase.case_path(case, _cases_root()) / "question.json"
    q = json.loads(qpath.read_text())
    seats = [s for s in staff["seats"] if s["seat"] in bbbrief.roster()]
    asked = False
    for seat, ask in ((RED, red_question), (WILD, wild_question), (SCOUT, scout_question)):
        if any(s["seat"] == seat for s in seats) and seat not in q.get("seat_questions", {}):
            q.setdefault("seat_questions", {})[seat] = ask(case, run)
            asked = True
    if asked:
        _write_json(qpath, q)
    from bb import newjobs                # the forecasters' new jobs: fixed for this run here, when they are on
    newjobs.start(rdir, q, bool(staff.get("night_desk")))
    out, skipped = [], []
    for s in seats:
        seat = s["seat"]
        if seat not in q.get("seat_questions", {}):
            skipped.append({"seat": seat, "why": "question.json asks this seat nothing"})
            continue
        path = bbbrief.write_brief(case, seat, run, root=_cases_root())
        frozen = {}
        if staff.get("night_desk"):   # the lock: the night desk spawns its frozen seat files (bb/kvsnapshot.py)
            from bb import kvsnapshot
            if (config.ROOT / ".claude/agents" / f"{kvsnapshot.agent_name(seat)}.md").is_file():
                frozen = {"agent": kvsnapshot.agent_name(seat)}
        out.append({"seat": seat, "brief": str(path.relative_to(config.ROOT)), **frozen,
                    **spawn_model(seat, s.get("model")), "round": "challenge" if seat in CHALLENGE_SEATS else "r1",
                    **({"inline": True} if seat == SCOUT else {})})
    return {"ok": True, "round_one": [o for o in out if o["round"] == "r1"],
            "challenge": [o for o in out if o["round"] == "challenge"], "skipped": skipped}


# ---- memos and moves ----------------------------------------------------------------------------

def _memo(path: Path) -> dict | None:
    chk = path.with_name(path.stem + ".check.json")
    if not path.is_file():
        return None
    if chk.is_file():
        c = json.loads(chk.read_text())
        if not c.get("ok") or c.get("null"):
            return None
    return json.loads(path.read_text())


def latest_memos(rdir: Path) -> dict[str, dict]:
    """Each analyst's newest valid memo: round two if filed, else round one."""
    out: dict[str, dict] = {}
    for rnd in ("r1", "r2"):
        d = rdir / "memos" / rnd
        for p in sorted(d.glob("*.json")) if d.is_dir() else []:
            if p.name.endswith(".check.json"):
                continue
            m = _memo(p)
            if m:
                out[m.get("seat", p.stem)] = m
    return out


def verdicts(rdir: Path) -> dict[tuple[str, str], dict]:
    m = _memo(rdir / "challenge" / f"{RED}.json")
    vs = ((m or {}).get("seat_extra") or {}).get("move_verdicts") or []
    return {(v.get("seat"), v.get("mechanism_code")): v for v in vs if isinstance(v, dict)}


def _key(arg: str) -> tuple[tuple[str, str], str]:
    head, _, reason = arg.partition("=")
    seat, _, code = head.partition(":")
    if not (seat and code and reason.strip()):
        raise ValueError(f"expected SEAT:CODE=reason, got {arg!r}")
    return (seat.strip(), code.strip()), reason.strip()


def _jobs(rdir: Path) -> dict | None:
    """The run's new jobs (bb.newjobs), or None: the desk as it always was."""
    try:
        return json.loads((rdir / "jobs.json").read_text())
    except (OSError, ValueError):
        return None


def _not_theirs(seat: str, event: str, shut: dict[str, str], jobs: dict | None) -> str | None:
    """Why this forecaster's change to this number isn't taken, whatever it says; None when it may be."""
    if event in shut:
        return shut[event]
    if jobs and seat not in jobs["movers"]:
        return "this forecaster reports and doesn't change numbers"
    return None


def build_accept(rdir: Path, rejects: dict, novel_ok: dict, final: bool) -> dict:
    """accept.json for bb assemble. Registered moves are accepted unless the Chief rejects them
    with a reason. A novel (NEW_*) move needs the Red Team not to have rebutted it, or the Chief's
    written reason (section 7). Scenario reweights wait for a scenarios file."""
    has_scen = (rdir / "scenarios.json").is_file()
    vmap = verdicts(rdir) if final else {}
    moves, notes = [], []
    shut, jobs = bbasm.closed_in(rdir), _jobs(rdir)
    memos = latest_memos(rdir)
    wild = _memo(rdir / "challenge" / f"{WILD}.json") if final else None
    if wild:
        memos[WILD] = wild      # level 4.4b: the Wildcard proposes after round one, beside the Red Team
    for seat, memo in sorted(memos.items()):
        for mv in memo.get("moves") or []:
            k = (seat, mv["mechanism_code"])
            v = vmap.get(k, {})
            rebutted = v.get("verdict") == "rebut"
            entry = {"seat": seat, "event": mv["event"], "mechanism_code": mv["mechanism_code"],
                     "form": mv["form"], "target": mv["target"], "magnitude": mv["magnitude"],
                     "accepted": True, "reason": "accepted", "red_team": v.get("verdict")}
            novel = mv["mechanism_code"].startswith("NEW_")
            if novel:
                entry |= {"check": mv["target"], "rebutted": rebutted}
            if why := _not_theirs(seat, mv["event"], shut, jobs):      # nobody's to accept, so the Chief isn't asked
                entry |= {"accepted": False, "reason": why, "closed": True}
            elif k in rejects:
                entry |= {"accepted": False, "reason": rejects[k]}
            elif mv["form"] == "scenario_reweight" and not has_scen and mv["target"] not in bbasm.BUILTIN_SCENARIOS:
                entry |= {"accepted": False, "reason": "it reweights a scenario code doesn't have (on snow, rain, ice or wind, target S-under or S-over)"}
            elif novel and rebutted and k not in novel_ok:
                entry |= {"accepted": False, "reason": "novel move rebutted by the Red Team"}
            elif seat == WILD and k not in novel_ok:
                entry |= {"accepted": False, "reason": "a Wildcard move needs the Chief's written acceptance"}
            elif novel and rebutted:
                entry |= {"reason": novel_ok[k]}
            elif not final:
                entry["reason"] = "provisional, before the challenge"
            if entry["accepted"]:
                try:
                    bbasm.check_move(entry)
                except (bbasm.MoveError, KeyError) as e:
                    entry |= {"accepted": False, "reason": f"refused by code: {e}"}
            moves.append(entry)
    for k in set(rejects) | set(novel_ok):
        if not any((m["seat"], m["mechanism_code"]) == k for m in moves):
            notes.append(f"no proposed move {k[0]}:{k[1]}")
    return {"moves": moves, "notes": notes} | ({"closed": shut} if shut else {})


def provisional(case: str, run: str) -> dict:
    rdir = _rdir(case, run)
    acc = build_accept(rdir, {}, {}, final=False)
    _write_json(rdir / "accept-provisional.json", acc)
    inputs = bbasm.run_inputs(rdir)
    sp = rdir / "scenarios.json"
    rec = bbasm.assemble(_q(case), inputs, acc, json.loads(sp.read_text()) if sp.is_file() else None)
    _write_json(rdir / "assembled-provisional.json", rec)
    return {"ok": True, "moves": len(acc["moves"]), "path": str((rdir / "assembled-provisional.json").relative_to(config.ROOT))}


def challenge(case: str, run: str) -> dict:
    """The Red Team's objections for the analysts, numbers removed (Red Team tab)."""
    rdir = _rdir(case, run)
    m = _memo(rdir / "challenge" / f"{RED}.json")
    path = rdir / "challenge" / "for-seats.md"
    if not m:
        lines = ["# Challenge", "", "The Red Team filed no valid memo. Revise only on your own evidence."]
    else:
        ex = m.get("seat_extra") or {}
        lines = ["# The Red Team's challenge (numbers removed)", "", "## Verdicts on proposed moves", ""]
        for v in ex.get("move_verdicts") or []:
            lines.append(f"- {v.get('seat')}: {v.get('mechanism_code')}: {v.get('verdict')}. "
                         f"{NUM.sub('[n]', str(v.get('reason', '')))}")
        lines += ["", "## Objections", ""]
        for a in ex.get("audit") or []:
            lines.append(f"- {NUM.sub('[n]', str(a))}")
        for b in ex.get("bust_stories") or []:
            lines.append(f"- Bust story: {NUM.sub('[n]', str(b.get('text', b) if isinstance(b, dict) else b))}")
        lines += ["", "Hand back one round 2 memo: fill `ratings` and a `revision` line (withdrew, changed "
                  "or held, and exactly why)."]
    w = _memo(rdir / "challenge" / f"{WILD}.json")
    wx = (w or {}).get("seat_extra") or {}
    wl = []
    for c in (wx.get("s_other") or [])[:4]:
        text = (c.get("mechanism") or c.get("text")) if isinstance(c, dict) else c
        sign = c.get("signpost") if isinstance(c, dict) else None
        if text:
            wl.append(f"- {NUM.sub('[n]', str(text))}" + (f" Signpost: {NUM.sub('[n]', str(sign))}" if sign else ""))
    if wx.get("worst_case"):
        wl.append(f"- Reasonable worst case: {NUM.sub('[n]', str(wx['worst_case']))}")
    sc = []
    try:
        sc = json.loads((rdir / "scout.json").read_text()).get("items") or []
    except (OSError, ValueError):
        pass
    for it in sc[:8]:
        wl.append(f"- Scout (unofficial, grade {it.get('grade')}, {it.get('source_host')}): "
                  f"{NUM.sub('[n]', str(it.get('what', '')))} ({NUM.sub('[n]', str(it.get('where', '')))})")
    if wl:
        tail = lines.pop() if m else None
        lines += ["", "## Outside the main story (the Wildcard and the Scout, numbers removed)", "", *wl, "",
                  "Say in your revision whether any of these changes your view."]
        if tail:
            lines += ["", tail]
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, ("\n".join(lines) + "\n").encode())
    return {"ok": True, "path": str(path.relative_to(config.ROOT)), "red_team_memo": bool(m), "wildcard_memo": bool(w)}


def accept(case: str, run: str, rejects: list[str], novel: list[str]) -> dict:
    rdir = _rdir(case, run)
    rj = dict(_key(a) for a in rejects)
    nv = dict(_key(a) for a in novel)
    acc = build_accept(rdir, rj, nv, final=True)
    _write_json(rdir / "accept.json", acc)
    return {"ok": True, "accepted": sum(m["accepted"] for m in acc["moves"]),
            "rejected": [f"{m['seat']}:{m['mechanism_code']} ({m['reason']})" for m in acc["moves"] if not m["accepted"]],
            "notes": acc["notes"]}


# ---- WeatherNext 3 for the briefing ------------------------------------------------------------

def wn3_event(series, var: str, ev, cfg: dict) -> dict | None:
    """Largest hourly chance of crossing the line over the window (the pre-registered form),
    and the window extreme of p10/p50/p90. None unless every hour is covered."""
    import math
    from bb import wn3fetch
    k = cfg["kville"]
    pos = {int(h): n for n, h in enumerate(series.lead_h)}
    hours = wn3fetch.event_leads(series.init, ev)
    if not hours or any(h not in pos for h in hours) or f"{var}_p50" not in series.values:
        return None
    probs, lo, mid, hi = [], [], [], []
    for h in hours:
        i = pos[h]
        a, b, c = (float(series.values[f"{var}_{st}"][i]) for st in ("p10", "p50", "p90"))
        if not all(math.isfinite(x) for x in (a, b, c)):
            return None
        sig = max((c - a) / (2 * float(k["z90"])), float(k["sigma_floor_k"]))
        below = 0.5 * (1.0 + math.erf((ev.threshold - b) / sig / math.sqrt(2.0)))
        probs.append(below if ev.kind == "temp_min" else 1 - below)
        lo.append(a)
        mid.append(b)
        hi.append(c)
    ext = min if ev.kind == "temp_min" else max
    return {"p": round(max(probs), 4), "p_method": "max_hourly", "p10_k": round(ext(lo), 2),
            "p50_k": round(ext(mid), 2), "p90_k": round(ext(hi), 2), "hours": len(hours),
            "lead_start_h": int(min(hours)),
            "hourly": [[round(x, 2) for x in t] for t in zip(lo, mid, hi)]}


def wn3_nights(series, var: str, ev, tz: str) -> list[dict]:
    """The low (or high) of each whole local day of the window that this run covers, p10/p50/p90 at the day's most extreme hour"""
    import math
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    if f"{var}_p50" not in series.values:
        return []
    by: dict = {}
    for i, h in enumerate(series.lead_h):
        t = series.init + timedelta(hours=int(h))
        v = [float(series.values[f"{var}_{st}"][i]) for st in ("p10", "p50", "p90")]
        if ev.start <= t < ev.end and all(math.isfinite(x) for x in v):
            by.setdefault(t.astimezone(ZoneInfo(tz)).date().isoformat(), []).append(v)
    pick = min if ev.kind == "temp_min" else max
    out = []
    for d, vs in sorted(by.items()):
        if len(vs) >= 23:                 # a whole day (23 hours when the clocks go forward)
            lo, mid, hi = pick(vs, key=lambda v: v[1])
            out.append({"date": d, "p10_k": round(lo, 2), "p50_k": round(mid, 2), "p90_k": round(hi, 2)})
    return out


def _arrived(cache, init, kind: str) -> str | None:
    """When the run was first seen: in the files for the station head, in BigQuery for the grid
    (files if BigQuery has no time yet). None when the fetch log has no row for the run."""
    row = (getattr(cache, "arrivals", None) or {}).get(int(init.timestamp()))
    if not row:
        return None
    t = row[1] if kind == "surface" and row[1] else row[0]
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def wn3(case: str, run: str, cache=None) -> dict:
    from datetime import datetime, timezone
    from bb import events, output, runmeta
    cfg = config.load("wn3")
    q = _q(case)
    places = config.load("places")["places"]
    near = float(cfg["desk"]["event_near_deg"])
    rows, gaps, reach = [], [], []
    newest = None
    if cache is None:
        try:
            from bb import wn3cache
            cache = wn3cache.load()
        except Exception as e:  # noqa: BLE001 - WN3 is never on the critical path
            cache, gaps = None, [f"wn3: cache unreadable ({type(e).__name__})"]
    for ej in q["events"]:
        try:
            ev = events.parse(ej)
        except events.EventError as e:
            gaps.append(f"{ej.get('id')}: {e}")
            continue
        if ev.kind not in ("temp_min", "temp_max"):
            gaps.append(f"{ev.id}: WN3 has no {ev.kind} product (temperature only)")
            continue
        place = next((n for n in cfg["fetch"]["places"]
                      if abs(places[n]["lat"] - ev.lat) <= near and abs(places[n]["lon"] - ev.lon) <= near), None)
        if place is None:
            gaps.append(f"{ev.id}: WN3 is fetched only for {', '.join(cfg['fetch']['places'])}")
            continue
        got = None
        for kind, var, label in (("station", cfg["variables"]["station"][0], "station head"),
                                 ("surface", "temperature_2m", "0.1 degree grid")):
            s = cache.newest(place, kind) if cache else None
            r = wn3_event(s, var, ev, cfg) if s is not None else None
            if r:
                got = {"event": ev.id, "place": place, "source": label, "init_utc": s.init.strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "arrived_utc": _arrived(cache, s.init, kind)} | r
                newest = max(newest, s.init) if newest else s.init
                break
        if got and cache:
            from bb import wn3 as wn3mod
            keys = sorted(k for k in getattr(cache, "products", {}) if k[1] == place and k[2] == "surface"
                          and wn3mod.is_main(cache.products[k].init))
            s = cache.products[keys[-1]] if keys else None
            g = wn3_event(s, "temperature_2m", ev, cfg) if s is not None else None
            if g:
                got |= {"grid_hourly": g["hourly"], "grid_init_utc": s.init.strftime("%Y-%m-%dT%H:%M:%SZ")}
        if got:
            rows.append(got)
        else:
            gaps.append(f"{ev.id}: no stored WN3 run covers the whole window at {place}")
            s = cache.newest(place, "surface") if cache else None
            nights = wn3_nights(s, "temperature_2m", ev, places[place].get("tz") or "America/New_York") if s is not None else []
            if nights:
                far = (min if ev.kind == "temp_min" else max)(range(len(nights)), key=lambda i: nights[i]["p50_k"])
                reach.append({"event": ev.id, "kind": ev.kind, "place": place, "init_utc": s.init.strftime("%Y-%m-%dT%H:%M:%SZ"),
                              "arrived_utc": _arrived(cache, s.init, "surface"), "nights": nights, "far": far})
                newest = max(newest, s.init) if newest else s.init
    rec = output.Record("bb wn3 event", "wn3-cache (Google DeepMind WeatherNext 3 summary layer)",
                        datetime.now(timezone.utc), {"events": rows, "reach": reach, "attribution": cfg["attribution"]},
                        runmeta.current(), model_run_utc=newest, native_step_h=1.0, gaps=gaps)
    ref, _ = output.save(rec, case)
    return {"ok": True, "ref": ref, "events": [{"event": r["event"], "index": i, "source": r["source"]}
                                                for i, r in enumerate(rows)], "reach": len(reach), "gaps": gaps,
            "attribution": cfg["attribution"]}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["next"]:          # the driver (desk reliability segments 7-9)
        from bb import desknext
        return desknext.main(argv[1:])
    ap = argparse.ArgumentParser(prog="bb.desk")
    ap.add_argument("action", choices=["briefs", "provisional", "challenge", "wn3", "accept"])
    ap.add_argument("--case", required=True)
    ap.add_argument("--run", required=True)
    ap.add_argument("--reject", action="append", default=[])
    ap.add_argument("--accept-novel", action="append", default=[])
    a = ap.parse_args(argv)
    try:
        if a.action == "briefs":
            out = briefs(a.case, a.run)
        elif a.action == "provisional":
            out = provisional(a.case, a.run)
        elif a.action == "challenge":
            out = challenge(a.case, a.run)
        elif a.action == "wn3":
            out = wn3(a.case, a.run)
        else:
            out = accept(a.case, a.run, a.reject, a.accept_novel)
    except (bbcase.CaseError, bbasm.MoveError, OSError, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
