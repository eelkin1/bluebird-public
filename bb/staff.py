"""`bb staff`: which seats work a case, and on which model (level 3.2).

Reads `config/staffing.yaml`, the one staffing table (Product Document section 8; Agent Manual,
Chief tab step 6 and The seats). The rules in code, so the Chief never picks a model:

- round one by lead time (hours from the case's `asked_utc` to the earliest event window start);
  under 2 days the Ensemble Analyst joins only while the event is in doubt (any event's p_base
  inside the in-doubt band, or no baseline yet);
- tiers: quick has no seats; standard takes at most four analysts plus the Red Team on Opus; full
  (Briefing level) adds the Wildcard, the Scout if it shipped and the Standards Editor, and runs
  the Red Team on `claude-fable-5-2` (Opus when Fable is unavailable);
- escalation: a full case inside 72 hours runs the Ensemble (and Pattern) seat on Opus;
- a quiet morning (step 4 Q3): the 7:00 am briefing drops the seats in `quiet_morning.drop` unless a plan starts
  within its `plan_days` or the forecast is in doubt (`full_team_why`); nothing else is ever trimmed;
- the gated K-ville night desk is Local, Red Team (Opus), Observations and Wildcard;
- only seats whose stage has come and whose agent file exists in `.claude/agents/` are staffed;
  the rest are listed under `not_built` or `later` so the Chief can say who is missing.

    bb staff --case <id> [--run RUN] [--p-base P ...] [--no-fable]
    bb staff --night-desk [--case <id>] [--run RUN]

prints {"ok": true, "seats": [{"seat", "model", "effort", "why"}], ...}; exit 0, or 1 when the
case can't be read. With --run, p_base comes from that run's baseline.json when --p-base is
not given, and the same record is written to cases/<id>/runs/<run>/staff.json.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import case as bbcase
from bb import config
from bb.output import atomic_write

AGENTS = config.ROOT / ".claude" / "agents"


class StaffError(ValueError):
    pass


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def lead_hours(q: dict) -> float:
    start = min(_t(ev["window"]["start_utc"]) for ev in q["events"])
    return (start - _t(q["asked_utc"])).total_seconds() / 3600.0


def end_lead_hours(q: dict) -> float:
    end = max(_t(ev["window"]["end_utc"]) for ev in q["events"])
    return (end - _t(q["asked_utc"])).total_seconds() / 3600.0


def bands_spanned(lead_h: float, end_h: float, cfg: dict) -> list[dict]:
    """Every lead band the events' windows reach into, nearest first (JC-89: a month-long
    question asked today needs the long-range seats too, not only the under-2-day ones)."""
    out = []
    for b in cfg["lead_bands"]:
        lo = b["min_h"] if b["min_h"] is not None else float("-inf")
        hi = b["max_h"] if b["max_h"] is not None else float("inf")
        if lo < end_h and hi > lead_h:
            out.append(b)
    return sorted(out, key=lambda b: b["min_h"] if b["min_h"] is not None else float("-inf"))


def band_for(lead_h: float, cfg: dict) -> dict:
    for b in cfg["lead_bands"]:
        lo = b["min_h"] if b["min_h"] is not None else float("-inf")
        hi = b["max_h"] if b["max_h"] is not None else float("inf")
        if lo <= lead_h < hi:
            return b
    raise StaffError(f"no lead band holds {lead_h:.1f} h")


def in_doubt(p_base: list[float] | None, cfg: dict) -> bool:
    if not p_base:
        return True
    lo, hi = cfg["in_doubt"]["p_low"], cfg["in_doubt"]["p_high"]
    return any(lo <= p <= hi for p in p_base)


def votes_apart(baseline: dict, cfg: dict) -> bool:
    """"""
    top = float(cfg["quiet_morning"]["vote_spread"])
    for e in baseline.get("events") or []:
        v = [float(p) for p in ((e.get("snow_blend") or {}).get("votes") or {}).values() if p is not None]
        if len(v) > 1 and max(v) - min(v) > top + 1e-9:
            return True
    return False


def full_team_why(q: dict, p_base: list[float] | None, cfg: dict, root: Path | None = None) -> str | None:
    """Why this case gets the full team, or None on a quiet morning. Anything that can't be read means the full team."""
    c = cfg.get("quiet_morning") or {}
    if not c.get("enabled"):
        return "quiet mornings are switched off"
    if not str(q.get("case") or "").startswith("morning-"):
        return "he asked for it"
    if in_doubt(p_base, cfg):
        return "the forecast is in doubt" if p_base else "no number yet"
    try:
        from bb import morningbrief, plans
        now = _t(q["asked_utc"])
        for p in plans.upcoming(now, root):
            pl = p.get("place")
            abroad = isinstance(pl, dict) and not morningbrief._in_us(pl["lat"], pl["lon"])
            if _t(p["start"]) <= now + timedelta(days=float(c["plan_days"])) and not abroad:
                return f"a plan within {c['plan_days']} days"
        if _open_alert(q, now, root):
            return "the Standing Watch has an open alert"
    except Exception as e:  # noqa: BLE001 - never trim the team on a guess
        return f"couldn't check for a quiet morning ({type(e).__name__})"
    return None


def _open_alert(q: dict, now: datetime, root: Path | None) -> bool:
    """"""
    from bb import morningbrief, planpush
    rec = morningbrief._screen(root)
    if not rec:
        raise StaffError("no Standing Watch record")
    z = ZoneInfo(morningbrief.cfg()["tz"])
    today = now.astimezone(z).date()
    near = (today + timedelta(days=1)).isoformat()
    end = (max(_t(e["window"]["end_utc"]) for e in q["events"]) - timedelta(seconds=1)).astimezone(z).date().isoformat()
    until = {}
    for pl in rec.get("places", []):
        if pl.get("role") == "home" or pl.get("here"):
            until[pl["id"]] = near
        elif q.get("plan_id") and pl.get("plan_id") == q["plan_id"]:
            until[pl["id"]] = max(near, end)
    return any(c.get("level") in ("watching", "heads_up") and c.get("place") in until
               and c.get("first", "") <= until[c["place"]] and c.get("last", "9999") >= today.isoformat()
               and not planpush.elsewhere(c | {"last": min(c["last"], until[c["place"]])}, rec)
               for c in rec.get("cards", []))


def _built(seat: str, agents_dir: Path) -> bool:
    return (agents_dir / f"{seat}.md").is_file()


def _model(seat: str, tier: str | None, lead_h: float | None, cfg: dict, fable_ok: bool,
           night_desk: bool) -> tuple[str, str]:
    base = cfg["seats"][seat]["model"]
    rt = cfg["red_team_fable"]
    if seat == "red-team" and not night_desk and tier in rt["tiers"]:
        if fable_ok:
            return rt["model"], f"Red Team on Fable at the {tier} tier"
        return rt["fallback"], "Fable unavailable: Red Team falls back to Opus"
    esc = cfg["escalation"]
    if (not night_desk and tier == esc["tier"] and lead_h is not None
            and lead_h < esc["max_lead_h"] and seat in esc["seats"]):
        return esc["model"], f"escalated: {tier} tier inside {esc['max_lead_h']} h"
    return base, "seat default"


def staff(q: dict | None, cfg: dict | None = None, *, p_base: list[float] | None = None,
          fable_ok: bool = True, night_desk: bool = False,
          agents_dir: Path | None = None, quiet: bool = False) -> dict:
    cfg = cfg or config.load("staffing")
    agents_dir = agents_dir or AGENTS
    stage = cfg["stage"]
    wanted: list[tuple[str, str]] = []  # (seat, why)
    trim = cfg["quiet_morning"] if quiet and not night_desk else None
    jobs = config.load("newjobs")            # with the forecasters' new jobs on, more of them rest on a quiet morning
    rest = jobs["quiet_rest"] if jobs.get("enabled") is True else []
    rested: list[str] = []
    tier = lead_h = band = None

    if night_desk:
        wanted = [(s, "K-ville night desk") for s in cfg["night_desk"]]
    else:
        if q is None:
            raise StaffError("a case is needed unless --night-desk")
        tier = q["tier"]
        lead_h = lead_hours(q)
        b = band_for(lead_h, cfg)
        band = b["name"]
        if tier != "quick":
            analysts = [(s, f"lead {band}") for s in b["before_freeze"]]
            if b.get("if_in_doubt") and in_doubt(p_base, cfg):
                analysts += [(s, f"lead {band}, event in doubt") for s in b["if_in_doubt"]]
            if cfg.get("window_spans_bands"):
                for ob in bands_spanned(lead_h, end_lead_hours(q), cfg):
                    if ob is not b:
                        analysts += [(s, f"window reaches {ob['name']}") for s in ob["before_freeze"]]
            if stage == "after_tenting":
                analysts += [(s, f"lead {band}, after tenting") for s in b["after_tenting"]]
                if q["playbook"] == "flight":
                    analysts += [(s, "flight question") for s in cfg["flight_seats"]]
            analysts = [a for i, a in enumerate(analysts) if a[0] not in {x[0] for x in analysts[:i]}]
            cap = cfg["tiers"][tier]["analysts_max"]
            if cap is not None:
                analysts = analysts[:cap]
            wanted = analysts + [(s, f"{tier} tier") for s in cfg["tiers"][tier].get("add", [])]

    seats, not_built, later, seen = [], [], [], set()
    for seat, why in wanted:
        if seat in seen:
            continue
        seen.add(seat)
        row = cfg["seats"][seat]
        if trim and seat in [*trim["drop"], *rest]:
            rested.append(seat)
            continue
        if row["stage"] == "after_tenting" and stage != "after_tenting":
            later.append(seat)
            continue
        if seat == "scout" and not cfg.get("scout_shipped"):
            later.append(seat)
            continue
        if not _built(seat, agents_dir):
            not_built.append(seat)
            continue
        model, mwhy = _model(seat, tier, lead_h, cfg, fable_ok, night_desk)
        if trim:
            model, mwhy = (trim["red_team_model"] if seat == "red-team" else row["model"]), "quiet morning"
        seats.append({"seat": seat, "model": model, "effort": row["effort"],
                      "why": f"{why}; {mwhy}"})

    return {"ok": True, "case": (q or {}).get("case"), "tier": tier,
            "night_desk": night_desk, "lead_h": None if lead_h is None else round(lead_h, 2),
            "lead_band": band, "stage": stage, "seats": seats,
            "not_built": not_built, "later": later, "quiet": bool(trim), "rested": rested}


USUAL = ("local-analyst", "ensemble-analyst", "observations-analyst", "mesoscale-analyst", "red-team")


def usual_team(case: str, run: str) -> dict:
    """"""
    seats = [{"seat": s, "model": None, "effort": None, "why": "the usual team; staffing failed"} for s in USUAL if _built(s, AGENTS)]
    rec = {"ok": True, "case": case, "tier": "full", "night_desk": False, "seats": seats, "not_built": [], "later": [],
           "quiet": False, "rested": [], "full_team_why": "staffing failed"}
    atomic_write(bbcase.run_dir(case, run) / "staff.json", (json.dumps(rec, indent=1) + "\n").encode())
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb staff")
    ap.add_argument("--case")
    ap.add_argument("--run")
    ap.add_argument("--night-desk", action="store_true")
    ap.add_argument("--p-base", type=float, action="append",
                    help="an event's baseline probability (0-1); repeat per event")
    ap.add_argument("--no-fable", action="store_true", help="Fable unavailable or allowance used")
    a = ap.parse_args(argv)
    try:
        q, p_base, base = None, a.p_base, None
        if a.case:
            q = json.loads((bbcase.case_path(a.case) / "question.json").read_text())
            bl = bbcase.run_dir(a.case, a.run) / "baseline.json" if a.run else None
            if bl is not None and bl.is_file():
                base = json.loads(bl.read_text())
            if p_base is None and base:
                p_base = [e["p_base"] for e in base["events"]
                          if e.get("p_base") is not None] or None
        nd = a.night_desk or bool(q and q.get("night_desk"))      # level 4.4b: bb.nightdesk frames these
        why = full_team_why(q, p_base, config.load("staffing"), config.ROOT) if q and not nd else "night desk"
        if why is None and base and votes_apart(base, config.load("staffing")):
            why = "the models disagree"
        rec = staff(q, p_base=p_base, fable_ok=not a.no_fable, night_desk=nd, quiet=why is None)
        rec["full_team_why"] = why
        if a.run:
            if not a.case:
                raise StaffError("--run needs --case")
            path = bbcase.run_dir(a.case, a.run) / "staff.json"
            atomic_write(path, (json.dumps(rec, indent=1) + "\n").encode())
            rec["path"] = str(path.relative_to(config.ROOT))
    except (StaffError, bbcase.CaseError, OSError, ValueError, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps(rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
