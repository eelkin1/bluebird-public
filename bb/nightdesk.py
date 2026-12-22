"""The K-ville night desk (K-ville v1.1; Product Document section 19 "The night desk"; level 4.4b).

When the code gate (`bb gate`) opens on a shift night, the desk convenes at the desk slot: Local,
Observations, the Red Team (Opus) and the Wildcard argue tonight in physical moves, through the same
desk driver as a briefing (`bb.desknext`). This module is the K-ville side of it:

- `frame`: code writes tonight's case (`cases/kville-<night>/question.json`): one event, the K-ville
  point's minimum below the H32 line (32.5 °F, config kville.threshold) between the evening and the
  shift start (01:00, or 02:30 on Fri and Sat nights), and the seats' questions. The question carries
  `night_desk: true`, so `bb staff` staffs the night-desk seats and models (section 13).

Segment 6b adds the desk number (the seats' accepted moves carried onto the grace model's cold path);
6c the run step and the off switch. Nothing here runs unless `night_desk.mode` is shadow or on in
config/kville.yaml (it ships false: the desk is turned on in the first tenting week only if v1 is stable).

    python -m bb.nightdesk frame [--night YYYY-MM-DD] [--now ISO]

prints {"ok", "case", "path"}; exit 0 framed, 1 already framed for that night, 2 bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bb import backtest, config  # noqa: E402
from bb import case as bbcase  # noqa: E402
from bb.output import atomic_write  # noqa: E402

SEAT_QUESTIONS = {
    "local-analyst": ("Classify tonight's night type at K-ville and say whether the grace baseline's cold path is "
                      "missing anything the setup makes likely before the shift starts: damming, decoupling, cloud "
                      "or precipitation timing. Propose registered moves only where the mechanism is in the data."),
    "observations-analyst": ("Is tonight already running colder or warmer than the models at K-ville and KRDU (RTMA, "
                             "ECONet DURH, the stations)? Say whether the models' starting point is off, and name the "
                             "bust signal to watch before the shift starts."),
}


def _kv() -> dict:
    return config.load("kville")


def h32_k(kv: dict | None = None) -> float:
    """The H32 line: the app at or below 32 °F means a true reading below 32.5 °F (addendum 3.2)."""
    f = float((kv or _kv())["triggers"]["cold_f_at_or_below"]) + 0.5
    return round((f - 32.0) * 5.0 / 9.0 + 273.15, 4)


def case_id(night: date) -> str:
    return f"kville-{night:%Y%m%d}"


def question(night: date, now: datetime, kv: dict | None = None) -> dict:
    kv = kv or _kv()
    tz = kv["tz"]
    p = config.place("kville")
    seven = datetime(night.year, night.month, night.day, int(kv["night_desk"]["window_start_h"]), tzinfo=ZoneInfo(tz))
    start = max(seven, now.astimezone(ZoneInfo(tz)).replace(second=0, microsecond=0))
    ss = backtest.shift_start(night, kv)
    end = backtest.checkpoint_utc(night, ss, tz)
    day = night.strftime("%A")
    utc = lambda t: t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "schema": "question.v1", "case": case_id(night), "asked_utc": utc(now), "plan_id": None,
        "question": f"Will K-ville get a cold grace before the {day} night shift starts?",
        "playbook": "overnight_low", "tier": "standard", "night_desk": True,
        "events": [{
            "id": "E1", "variable": "air_temperature", "statistic": "min",
            "threshold": {"op": "<", "units": "K", "value": h32_k(kv)},
            "place": {"kind": "point", "name": p["name"], "lat": p["lat"], "lon": p["lon"]},
            "window": {"start_utc": utc(start), "end_utc": utc(end), "tz": tz},
            "verifying_source": "The Weather Channel app reading at K-ville (Owner's readings)",
            "wording": (f"K-ville's temperature falls below the grace line ({kv['threshold']['card_copy']}) "
                        f"between {start:%-I:%M %p} and the shift start at {ss} {day} night."),
        }],
        "seat_questions": dict(SEAT_QUESTIONS),
    }


def frame(night: date, now: datetime, root: Path | None = None) -> tuple[int, dict]:
    from bb import question as bbq
    q = question(night, now)
    errs = bbq.check(q)
    if errs:
        return 2, {"ok": False, "error": "; ".join(errs)}
    cdir = bbcase.case_path(q["case"], root)
    path = cdir / "question.json"
    if path.is_file():
        return 1, {"ok": True, "case": q["case"], "path": str(path), "note": "already framed for this night"}
    bbcase.new_case(q, f"d{now.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}", root, now)
    return 0, {"ok": True, "case": q["case"], "path": str(path)}


# --- the desk number (segment 6b, JC-147) ------------------------------------------------------
# The desk argues about a member event (E1: K-ville's low below the H32 line before the shift
# starts). Its accepted moves change that event's log-odds; the same change is carried onto the
# grace card's cold path, then Number A is recombined. The backstop is K-ville's 0.4, never the
# uncalibrated 1.2. Ice, snow, NWS and "other" paths are untouched: the desk's event is cold only.

def _backstop() -> float:
    return float(config.load("mechanisms")["rules"]["backstop_logodds"])


def delta_from(event: dict, cap: float | None = None) -> tuple[float, bool]:
    """(log-odds change the desk made on E1, clipped to the backstop; whether the clip bit)."""
    from bb import grace
    cap = _backstop() if cap is None else cap
    raw = grace.logit(float(event["p_team"])) - grace.logit(float(event["p_base"]))
    d = max(-cap, min(cap, raw))
    return d, abs(d - raw) > 1e-12


def desk_number(delta: float, paths: dict[str, float], p_raw: float) -> dict:
    """Carry `delta` onto the cold path and recombine. A programmed grace (Number A above what the
    weather paths give) is not the desk's to move: the desk number then equals the baseline."""
    from bb import grace
    base = grace.number_a(paths, programmed=False)
    if p_raw - base["number_a"] > 1e-6:
        return {"number_a": p_raw, "cold": paths.get("cold", 0.0), "programmed": True}
    cold = grace.logistic(grace.logit(float(paths.get("cold", 0.0))) + delta) if delta else float(paths.get("cold", 0.0))
    a = grace.number_a({**paths, "cold": cold}, programmed=False)
    return {"number_a": a["number_a"], "cold": cold, "programmed": False}


def shows_both(desk_a: float, base_a: float, kv: dict | None = None) -> bool:
    gap = float((kv or _kv())["night_desk"].get("show_both_points", 10)) / 100.0
    return abs(round(desk_a * 100) - round(base_a * 100)) >= round(gap * 100)


def _latest(night: date, root: Path, case: str | None = None) -> tuple[dict | None, dict | None, str | None]:
    """(newest assembled E1 for tonight's case, newest ladder slot result, run id)."""
    ev, run = None, None
    runs = bbcase.case_path(case or case_id(night), root / "cases") / "runs"
    for r in sorted(runs.iterdir()) if runs.is_dir() else []:
        f = r / "assembled.json"
        if f.is_file():
            evs = [e for e in json.loads(f.read_text()).get("events", []) if e.get("event") == "E1"]
            if evs:
                ev, run = evs[0], r.name
    slot = None
    sdir = root / "ops/runs/ladder" / night.isoformat()
    for f in sorted(sdir.glob("ld-*.json")) if sdir.is_dir() else []:
        rec = json.loads(f.read_text())
        if rec.get("p_raw") is not None and rec.get("paths"):
            slot = rec
    return ev, slot, run


def desk_path(night: date | str, root: Path | None = None) -> Path:
    return (root or config.ROOT) / "ops/runs/ladder" / str(night) / "desk.json"


def record(night: date, now: datetime, root: Path | None = None, run_id: str | None = None,
           case: str | None = None) -> tuple[int, dict]:
    """Write tonight's desk.json and its ledger line (issuer kville_desk). Exit 0 written,
    1 nothing to carry (no accepted desk run or no ladder result yet)."""
    from bb import ledger
    root = root or config.ROOT
    ev, slot, run = _latest(night, root, case)
    if ev is None or slot is None:
        return 1, {"ok": False, "note": "no assembled desk run or no ladder result for tonight yet"}
    d, clipped = delta_from(ev)
    dn = desk_number(d, slot["paths"], float(slot["p_raw"]))
    why = None
    wf = bbcase.case_path(case or case_id(night), root / "cases") / "runs" / str(run) / "why.txt"
    if wf.is_file():
        why, _ = check_why(wf.read_text(errors="replace"))
    rec = {"schema": "nightdesk.v1", "night": night.isoformat(), "case": case or case_id(night), "desk_run": run,
           "slot": slot["slot"], "made_utc": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "p_base_e1": ev["p_base"], "p_team_e1": ev["p_team"], "delta_logodds": round(d, 4),
           "clipped": clipped, "cold_before": slot["paths"].get("cold"), "cold_desk": round(dn["cold"], 4),
           "number_a_base": slot["p_raw"], "number_a_desk": round(dn["number_a"], 4),
           "programmed": dn["programmed"], "shows_both": shows_both(dn["number_a"], float(slot["p_raw"])),
           "why": why, "mode": mode(night=night)}
    p = desk_path(night, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(p, (json.dumps(rec, indent=1, sort_keys=True) + "\n").encode())
    if run_id:
        a = applied(rec["night"], slot["paths"], float(slot["p_raw"]), root)
        ledger.append([ledger_line(rec["night"], rec["slot"], rec["made_utc"], a, float(slot["p_raw"]))],
                      run_id, now, root=root / "ledger")
    return 0, {"ok": True, "path": str(p), **{k: rec[k] for k in ("number_a_base", "number_a_desk", "shows_both")}}


WHY_MAX = 160


def check_why(text: str) -> tuple[str | None, str | None]:
    """"""
    from bb import kvtext, safety
    t = " ".join((text or "").split())
    if not t:
        return None, "empty"
    if "\n" in (text or "").strip():
        return None, "more than one line"
    if len(t) > WHY_MAX:
        return None, f"longer than {WHY_MAX} characters"
    if any(c.isdigit() for c in t):
        return None, "contains a digit: the line carries no number (code shows the numbers)"
    low = t.lower()
    for w, _ in kvtext.WORDS:
        if w in low:
            return None, f"uses the odds word '{w}' (code adds odds words with their numbers)"
    try:
        safety.check_text(t)
    except safety.Unsafe as e:
        return None, f"unsafe wording: {e}"
    return t, None


def applied(night: str, paths: dict, p_raw: float, root: Path | None = None) -> dict | None:
    """"""
    p = desk_path(night, root)
    if not p.is_file() or not paths or p_raw is None:
        return None
    rec = json.loads(p.read_text())
    dn = desk_number(float(rec["delta_logodds"]), paths, float(p_raw))
    out = {"number_a_desk": round(dn["number_a"], 4), "delta_logodds": rec["delta_logodds"],
           "desk_run": rec.get("desk_run"), "programmed": dn["programmed"], "line": None, "why": None,
           "mode": mode(night=night)}
    if out["mode"] != "on":
        return out
    if not dn["programmed"] and shows_both(dn["number_a"], float(p_raw)):
        way = "higher" if dn["number_a"] > p_raw else "lower"
        out["line"] = (f"The forecast team reads tonight {way}: {round(dn['number_a'] * 100)}% "
                       f"(the model's number is {round(p_raw * 100)}%).")
    if rec.get("why"):
        out["why"] = f"Forecast team: {rec['why']}"
    return out


def card_line(night: str, paths: dict, p_raw: float, root: Path | None = None) -> str | None:
    a = applied(night, paths, p_raw, root)
    return a["line"] if a else None


def ledger_line(night: str, slot: str, made_utc: str, a: dict, p_raw: float) -> dict:
    return {"kind": "prediction", "issuer": "kville_desk", "event": "kville_grace_a", "night": night, "lead": 1,
            "made_utc": made_utc, "status": "ok", "p_raw": a["number_a_desk"], "p_baseline": round(float(p_raw), 4),
            "delta_logodds": a["delta_logodds"], "desk_run": a["desk_run"], "slot": slot,
            "shown": bool(a["line"]), "mode": a["mode"]}


# --- starting the night desk (segment 6c, JC-148) ------------------------------------------------

def mode(kv: dict | None = None, night: date | str | None = None) -> str:
    """off | shadow | on."""
    kv = kv or _kv()
    nd = kv["night_desk"]
    m = str(nd.get("mode", "off"))
    m = m if m in ("off", "shadow", "on") else "off"
    frm = nd.get("on_from")
    if m == "shadow" and frm and night is not None:
        frm = str(kv.get("first_tenting_night") if frm == "first_tenting_night" else frm)
        if str(night)[:10] >= frm[:10]:
            return "on"
    return m


def gate_nights(night: date, root: Path | None = None) -> list[dict]:
    """The gate's input"""
    _, slot, _ = _latest(night, root or config.ROOT)
    return [{"lead": 1, "p": float(slot["p_raw"]), "shift": True}] if slot is not None else []


def start(night: date, now: datetime, root: Path | None = None) -> tuple[int, dict]:
    """Does the night desk run tonight? Exit 0 with `fire` = `case:<id>;tier:standard` (framed), or
    exit 10 with the reason it doesn't (off, no ladder tonight, gate closed, already framed)."""
    from bb import gate
    root = root or config.ROOT
    kv = _kv()
    if (root / "ops" / "PAUSE").exists():          # level 5.1: paused runs give the baseline only
        return 10, {"fire": None, "why": "ops/PAUSE exists: baseline only, the night desk doesn't meet"}
    if mode(kv) == "off":
        return 10, {"fire": None, "why": "the night desk is switched off (config/kville.yaml night_desk.mode)"}
    from bb import lockstate                       # the lock (step 2 L1): no agents while K-ville code is unapproved
    lk = lockstate.state(root)
    if lk["night_desk_blocked"]:
        return 10, {"fire": None, "why": f"lock: {lk['say']}"}
    rows = gate_nights(night, root)
    if not rows:
        return 10, {"fire": None, "why": "no ladder refresh tonight: not a shift or dry-run night (or the 9:34 slot failed)"}
    g = gate.decide(rows, None)
    if not g["open"]:
        return 10, {"fire": None, "why": "gate closed: tonight's odds are outside the band", "gate": g}
    code, out = frame(night, now, root / "cases")
    if code == 1:
        return 10, {"fire": None, "why": "already framed tonight; that run answers"}
    if code:
        return 2, out
    return 0, {"fire": f"case:{case_id(night)};tier:standard", "gate": g, "mode": mode(kv, night)}


def night_of_question(q: dict) -> date | None:
    """The night a night-desk question is about: the local date its window opens (7 pm)."""
    if not q.get("night_desk"):
        return None
    w = q["events"][0]["window"]
    t = datetime.fromisoformat(w["start_utc"].replace("Z", "+00:00"))
    return t.astimezone(ZoneInfo(w.get("tz") or _kv()["tz"])).date()


def night_of_case(case: str) -> date | None:
    if not case.startswith("kville-"):
        return None
    try:
        return datetime.strptime(case[len("kville-"):], "%Y%m%d").date()
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.nightdesk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("frame")
    f.add_argument("--night", default=None, help="the night's local date (default: tonight)")
    f.add_argument("--now", default=None)
    r = sub.add_parser("record")
    r.add_argument("--night", default=None)
    r.add_argument("--now", default=None)
    r.add_argument("--run", default=None, help="run id for the ledger line (none: no ledger line)")
    r.add_argument("--case", default=None, help="the case (default kville-<night>)")
    st = sub.add_parser("start")
    st.add_argument("--night", default=None)
    st.add_argument("--now", default=None)
    a = ap.parse_args(argv)
    now = datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else datetime.now(timezone.utc)
    tz = ZoneInfo(_kv()["tz"])
    local = now.astimezone(tz)
    night = date.fromisoformat(a.night) if a.night else (local - timedelta(hours=12)).date() \
        if local.hour < 12 else local.date()
    if a.cmd == "start":
        code, out = start(night, now)
    else:
        code, out = frame(night, now) if a.cmd == "frame" else record(night, now, run_id=a.run, case=a.case)
    print(json.dumps(out))
    return code


if __name__ == "__main__":
    sys.exit(main())
