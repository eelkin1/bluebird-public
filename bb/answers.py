"""Question ids (never typed):
    plan:<plan id>:<kind>:<line>                         a plan's own question, window = the plan's start and end
    place:<lat>n<lon>w:<kind>:<line>:<start>-<end>       anything else; window as UTC yyyymmddThhZ

A record: `headline` (one chance, one amount range p10/p50/p90 in SI, one timing window), `derived` (each extra
figure with a `measures` label, so "Monday alone" can never pass for the trip total), `votes` (every source, with its
run time), `team` (moves applied, the forecasters' own estimates, dissent), `depth` ("fast" from Open-Meteo members
in seconds, "full" from GRIB members), `inputs_utc` (the newest model run used), `issued_utc`, `good_until_utc`,
`version`, `supersedes`. Percentages are rounded once, when the record is written (bb.render.display_pct), into
`shown`; no surface rounds again. A fast record never replaces a full one built from runs as new or newer.
When the amount range straddles the line, `lead` is "amount": surfaces lead with the amount and timing, chance second.

Files: answers/q/<file>.json (question + current record), answers/history/<YYYY-MM>.jsonl (every accepted version,
merged by union). Not on K-ville's path: K-ville keeps one record per night in kville/grace. Standard library only.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

from bb import config, render

DIR = "answers"
KINDS = {  # kind -> (variable, unit label for a line), SI lines
    "snow_total": ("snow_depth_new", "m"),
    "precip_total": ("precip_amount", "m"),
    "ice_total": ("ice_accretion", "m"),
    "gust_max": ("wind_gust", "m/s"),
    "temp_min": ("air_temperature", "K"),
    "temp_max": ("air_temperature", "K"),
}
GROUP_KIND = {"snow": "snow_total", "snow_major": "snow_total"}
DEPTHS = ("fast", "full")
SAFE = re.compile(r"[^a-z0-9._-]+")


class AnswerError(ValueError):
    pass


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def line_label(kind: str, line: float) -> str:
    """A stable text form of a line in SI: 0.0254 m -> "0.0254m"; 273.15 K -> "273.15K"."""
    unit = KINDS[kind][1].replace("/", "")
    return f"{float(line):.4f}".rstrip("0").rstrip(".") + unit


def place_key(lat: float, lon: float) -> str:
    return f"{abs(lat):.2f}{'n' if lat >= 0 else 's'}{abs(lon):.2f}{'w' if lon < 0 else 'e'}"


def question(kind: str, line: float, start_utc: str, end_utc: str, lat: float, lon: float, name: str,
             tz: str, plan_id: str | None = None, op: str = ">=", made_by: str = "code") -> dict:
    if kind not in KINDS:
        raise AnswerError(f"unknown kind {kind!r}")
    s, e = _parse(start_utc), _parse(end_utc)
    if e <= s:
        raise AnswerError("window ends before it starts")
    if plan_id:
        qid = f"plan:{plan_id}:{kind}:{line_label(kind, line)}"
    else:
        qid = (f"place:{place_key(lat, lon)}:{kind}:{line_label(kind, line)}:"
               f"{s.strftime('%Y%m%dT%HZ')}-{e.strftime('%Y%m%dT%HZ')}")
    return {"id": qid, "kind": kind, "variable": KINDS[kind][0], "op": op, "line": float(line),
            "window": {"start_utc": start_utc, "end_utc": end_utc},
            "place": {"name": name, "lat": float(lat), "lon": float(lon), "tz": tz},
            "plan_id": plan_id, "made_by": made_by}


def _line_for(group: str, place_code: str | None) -> float | None:
    hz = (config.load("tripwires").get("hazards") or {}).get(group) or {}
    lines = hz.get("event_m") or {}
    if not lines:
        return None
    if place_code and place_code in lines:
        return float(lines[place_code])
    vals = sorted(set(float(v) for v in lines.values()))
    return vals[0] if len(vals) == 1 else None      # a line that differs by place needs the place


def _want(plan: dict) -> dict | None:
    if isinstance(plan.get("want"), dict):
        return plan["want"]
    w = config.load("wants")
    start = _parse(plan["start"])
    season = "cold" if start.month in (w.get("cold_months") or []) else "warm"
    return ((w.get("defaults") or {}).get(plan.get("type")) or {}).get(season)


def plan_questions(plan: dict) -> list[dict]:
    """The questions a plan owns: its own window, the lines of the groups it wants. Code writes them, never a seat."""
    want = _want(plan)
    if not want or plan.get("status", "active") != "active":
        return []
    if plan.get("type") not in ("trip", "flight", None) and not isinstance(plan.get("want"), dict):
        return []            # a movie or a drive has its day's odds and hours (bb.wants), not a question of its own
    place = plan.get("place") or {}
    lat, lon = plan.get("lat", place.get("lat")), plan.get("lon", place.get("lon"))
    if lat is None or lon is None:
        return []
    out, seen = [], set()
    for g in want.get("groups") or []:
        kind = GROUP_KIND.get(g)
        line = _line_for(g, place.get("code")) if kind else None
        if kind is None or line is None:
            continue
        q = question(kind, line, plan["start"], plan["end"], lat, lon, plan.get("name") or place.get("name") or "",
                     plan.get("tz") or "America/New_York", plan_id=plan["id"])
        if q["id"] not in seen:
            seen.add(q["id"])
            out.append(q)
    return out


def _root(root: Path | None) -> Path:
    return (root or config.ROOT) / DIR


def _file(qid: str, root: Path | None) -> Path:
    return _root(root) / "q" / (SAFE.sub("_", qid.lower()).strip("_") + ".json")


def get(qid: str, root: Path | None = None) -> dict | None:
    p = _file(qid, root)
    if not p.exists():
        return None
    return json.loads(p.read_text())


def ensure(q: dict, root: Path | None = None) -> dict:
    """Write the question once. An existing question keeps its definition (a plan's window change is a new plan
    version: `reframe`)."""
    have = get(q["id"], root)
    if have is not None:
        return have
    doc = {"question": q, "current": None}
    _write(q["id"], doc, root)
    return doc


def reframe(q: dict, root: Path | None = None) -> dict:
    """A plan changed its window or place: same id, new definition, and the old record no longer answers it."""
    have = get(q["id"], root) or {"current": None}
    doc = {"question": q, "current": None}
    if have.get("current"):
        _history({"id": q["id"], "event": "reframed", "old_version": have["current"]["version"]}, root)
        doc["last_version"] = have["current"]["version"]
    _write(q["id"], doc, root)
    return doc


def _write(qid: str, doc: dict, root: Path | None) -> None:
    p = _file(qid, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    tmp.replace(p)


def _history(entry: dict, root: Path | None) -> None:
    month = (entry.get("issued_utc") or _utc(datetime.now(timezone.utc)))[:7]
    p = _root(root) / "history" / f"{month}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps(entry, sort_keys=True) + "\n")


def _prob(x: object, where: str) -> float:
    if not isinstance(x, (int, float)) or isinstance(x, bool) or math.isnan(x) or not 0 <= x <= 1:
        raise AnswerError(f"{where}: a chance must be a number from 0 to 1")
    return float(x)


def _check(rec: dict, q: dict) -> None:
    for k in ("headline", "votes", "depth", "inputs_utc", "issued_utc"):
        if k not in rec:
            raise AnswerError(f"record lacks {k}")
    if rec["depth"] not in DEPTHS:
        raise AnswerError(f"depth must be one of {DEPTHS}")
    h = rec["headline"]
    if h.get("p") is not None:
        _prob(h["p"], "headline")
    a = h.get("amount")
    if a is not None:
        if not all(isinstance(a.get(k), (int, float)) for k in ("p10", "p50", "p90")):
            raise AnswerError("amount needs p10, p50, p90")
        if not a["p10"] <= a["p50"] <= a["p90"]:
            raise AnswerError("amount percentiles out of order")
    if h.get("p") is None and a is None:
        raise AnswerError("a headline needs a chance or an amount")
    for d in rec.get("derived") or []:
        if not d.get("measures"):
            raise AnswerError(f"derived figure {d.get('id')!r} does not say what it measures")
        if d.get("p") is not None:
            _prob(d["p"], f"derived {d.get('id')}")
    for src, v in (rec.get("votes") or {}).items():
        if not isinstance(v, dict) or "run_utc" not in v:
            raise AnswerError(f"vote {src!r} needs its run time")
        if v.get("p") is not None:
            _prob(v["p"], f"vote {src}")
    _parse(rec["inputs_utc"])
    _parse(rec["issued_utc"])


def lead(q: dict, h: dict) -> str:
    """"amount" when the range straddles the line (the chance flips on small changes), else "chance"."""
    a = h.get("amount")
    if h.get("p") is None:
        return "amount"
    if a and q["op"] in (">=", ">") and a["p10"] < q["line"] < a["p90"]:
        return "amount"
    return "chance"


TEAM_EARLIER = "team_earlier"


def _carry_team(q: dict, cur: dict | None, rec: dict) -> None:
    """"""
    if not cur or rec["depth"] != "fast":
        return
    from zoneinfo import ZoneInfo
    tz = ZoneInfo((q.get("place") or {}).get("tz") or "America/New_York")
    day = _parse(rec["issued_utc"]).astimezone(tz).date()
    if cur["depth"] == "full" and cur["headline"].get("p") is not None:
        team = {"p": cur["headline"]["p"], "at_utc": cur["issued_utc"]}
    else:
        team = next((d for d in cur.get("derived") or [] if d.get("id") == TEAM_EARLIER), None)
    if not team or _parse(team["at_utc"]).astimezone(tz).date() != day:
        return
    rec["derived"] = [d for d in rec.get("derived") or [] if d.get("id") != TEAM_EARLIER] + [
        {"id": TEAM_EARLIER, "measures": "The team's number earlier today", "p": team["p"], "at_utc": team["at_utc"]}]


def put(qid: str, rec: dict, root: Path | None = None) -> tuple[bool, dict]:
    """Save a new version. -> (accepted, current). Refused (kept False) when a fast record would replace a full one
    built from runs as new or newer, or the record is older than the current one."""
    doc = get(qid, root)
    if doc is None:
        raise AnswerError(f"no question {qid!r}: ensure() it first")
    q, cur = doc["question"], doc.get("current")
    rec = json.loads(json.dumps(rec))
    _check(rec, q)
    if cur:
        if rec["issued_utc"] < cur["issued_utc"]:
            return False, cur
        if rec["depth"] == "fast" and cur["depth"] == "full" and cur["inputs_utc"] >= rec["inputs_utc"]:
            return False, cur
    _carry_team(q, cur, rec)
    h = rec["headline"]
    rec["shown"] = {"p": render.pct_text(h["p"]) if h.get("p") is not None else None}
    for d in rec.get("derived") or []:
        d["shown"] = render.pct_text(d["p"]) if d.get("p") is not None else None
    for v in (rec.get("votes") or {}).values():
        v["shown"] = render.pct_text(v["p"]) if v.get("p") is not None else None
    rec["lead"] = lead(q, h)
    rec["question_id"] = qid
    last = (cur or {}).get("version") or doc.get("last_version") or 0
    rec["version"] = int(last) + 1
    rec["supersedes"] = last or None
    rec["answer_id"] = f"{qid}#v{rec['version']}"
    doc["current"] = rec
    _write(qid, doc, root)
    _history({"id": qid, "event": "answer", **rec}, root)
    return True, rec


def questions(root: Path | None = None) -> list[dict]:
    d = _root(root) / "q"
    return [json.loads(p.read_text()) for p in sorted(d.glob("*.json"))] if d.exists() else []


def register_plans(plans: dict, root: Path | None = None) -> list[str]:
    """Every active plan's questions, written once. -> ids written or kept. A plan whose window changed is reframed."""
    ids = []
    for plan in plans.values():
        for q in plan_questions(plan):
            have = get(q["id"], root)
            if have is not None and (have["question"]["window"] != q["window"]
                                     or have["question"]["place"] != q["place"]):
                reframe(q, root)
            else:
                ensure(q, root)
            ids.append(q["id"])
    return ids



LABELS = {"noaa": "American ensemble alone", "ecmwf": "European ensemble alone", "canada": "Canadian ensemble alone",
          "short": "National Blend / WPC alone"}


def to_event(q: dict):
    from bb import events
    return events.Event(id=q["id"], kind=q["kind"], op=q["op"], threshold=float(q["line"]),
                        start=_parse(q["window"]["start_utc"]), end=_parse(q["window"]["end_utc"]),
                        lat=q["place"]["lat"], lon=q["place"]["lon"], place=q["place"]["name"])


def _gefs_full(ev, now, tz):
    from bb import snowens, snowfamilies
    entry, gaps = snowfamilies.begun_gefs_entry(ev, now) or (None, [])      # a trip under way (JC-S3-26)
    if entry is not None:
        return entry, gaps
    entry, more = snowens.event_entry(ev, now, tz)
    return entry, gaps + more


def _families(ev, now, fams):
    from bb import snowfamilies
    return snowfamilies.event_entries(ev, now, families=fams)


def pooled_amount(entries: dict) -> dict | None:
    """p10/p50/p90 of the trip total with each centre weighted equally (its quantiles, averaged). Nearest-rank
    member quantiles from each centre; never interpolated in time."""
    qs = [e for e in entries.values() if all(e.get(k) is not None for k in ("total_p10_m", "total_p50_m", "total_p90_m"))]
    if not qs:
        return None
    return {k: round(sum(e[f"total_{k}_m"] for e in qs) / len(qs), 5) for k in ("p10", "p50", "p90")}


def compute(q: dict, now: datetime, depth: str = "fast", short: tuple[float, str, str] | None = None,
            gefs_full=None, families=None) -> tuple[dict | None, list[str]]:
    """-> (record ready for put(), gaps). `short`: (p, label, run_utc) from the National Blend or WPC when it reaches
    the window (the caller has the snapshot). Fewer than two ensembles: no record (one alone is not the start)."""
    from bb import config as _c, snowfamilies, snowstart
    if depth not in DEPTHS:
        raise AnswerError(f"depth must be one of {DEPTHS}")
    if q["kind"] not in ("snow_total", "precip_total"):
        return None, [f"{q['kind']}: not computed by bb.answers yet"]
    ev = to_event(q)
    centres = _c.load("events")["centres"]
    gaps: list[str] = []
    entries: dict = {}
    if depth == "full":
        e, g = (gefs_full or _gefs_full)(ev, now, q["place"]["tz"])
        gaps += g
        if e:
            entries["gefs"] = e
        fams = snowfamilies.FAMILIES
    else:
        fams = snowfamilies.QUICK_FAMILIES
    got, g = (families or _families)(ev, now, fams)
    gaps += g
    entries.update({k: v for k, v in got.items() if k not in entries})
    votes = {centres.get(k, k): {"p": float(v["p"]), "run_utc": v["init_utc"], "members": v.get("n"),
                                 "product": v.get("product")}
             for k, v in entries.items() if v.get("p") is not None}
    if len(votes) < 2:
        return None, gaps + [f"{len(votes)} of 3 ensembles reached the window: no start"]
    s_p = None
    if short is not None:
        s_p, s_label, s_run = short
        votes["short"] = {"p": float(s_p), "run_utc": s_run, "product": s_label}
    p, basis = snowstart.combine({k: v["p"] for k, v in votes.items() if k != "short"}, short=s_p)
    derived = [{"id": f"alone:{k}", "measures": f"{LABELS.get(k, k)}: chance of the same event", "p": v["p"]}
               for k, v in votes.items()]
    runs = [v["run_utc"] for v in votes.values() if v.get("run_utc")]
    rec = {"headline": {"p": p, "amount": pooled_amount(entries), "window": None, "basis": basis},
           "derived": derived, "votes": votes, "team": None, "depth": depth,
           "inputs_utc": max(runs), "issued_utc": _utc(now), "good_until_utc": None, "gaps": gaps}
    return rec, gaps


# ---- the hourly and morning screens write the trip's answer (step 3, 3.1 rest) ------------------------------------
# The screen (bb.watch) counts a trip's whole stay over the plan's own window, the three ensembles from one pull
# (Open-Meteo, the fast depth), one equal vote each: the same window, event and counting as compute(depth="fast").
# Its stay row becomes the plan question's record here, so the trip card, the watch card, the push and the
# conversation read one number. A record is only written when a number or the runs changed.

def _quantiles(vals: list[float]) -> dict:
    s = sorted(vals)
    return {k: s[min(len(s) - 1, max(0, round(x * (len(s) - 1))))] for k, x in (("p10", .1), ("p50", .5), ("p90", .9))}


def from_stay_row(row: dict, issued_utc: str) -> dict | None:
    """A watch record's stay row -> an answer record (fast depth), or None when it lacks the votes or run times."""
    votes = row.get("votes") or {}
    runs = row.get("runs") or {}
    if row.get("snow_lo") is None or len(votes) < 2 or not all(c in runs for c in votes):
        return None
    vs = {c: {"p": float(v["snow_lo"]), "run_utc": runs[c], "product": "Open-Meteo members, the plan's window"}
          for c, v in votes.items() if v.get("snow_lo") is not None}
    if len(vs) < 2:
        return None
    mem = {c: m for c, m in (row.get("members_m") or {}).items() if m}
    amount = None
    if mem:
        qs = [_quantiles([float(x) for x in m]) for m in mem.values()]
        amount = {k: round(sum(q[k] for q in qs) / len(qs), 5) for k in ("p10", "p50", "p90")}
    window = None
    if row.get("timing"):
        from bb import dots
        try:
            b = dots.band_pooled(row["timing"])
        except (KeyError, ValueError, TypeError, IndexError):
            b = None
        if b:
            window = {"earliest_utc": b["earliest_utc"], "likely_utc": b["likely_utc"]}
    derived = [{"id": f"alone:{c}", "measures": f"{LABELS.get(c, c)}: chance of the same event", "p": v["p"]}
               for c, v in vs.items()]
    return {"headline": {"p": float(row["snow_lo"]), "amount": amount, "window": window, "basis": "ensembles"},
            "derived": derived, "votes": vs, "team": None, "depth": "fast",
            "inputs_utc": max(runs[c] for c in vs), "issued_utc": issued_utc, "good_until_utc": None, "gaps": []}


def _same(a: dict | None, b: dict) -> bool:
    if not a:
        return False
    return (a["headline"].get("p") == b["headline"].get("p") and a["headline"].get("amount") == b["headline"].get("amount")
            and a["headline"].get("window") == b["headline"].get("window") and a.get("inputs_utc") == b["inputs_utc"])


def from_watch(rec: dict, root: Path | None = None) -> list[str]:
    """Write each trip's 1 in question from a screen record's stay rows. -> question ids written (changed ones)."""
    from bb import plans
    rows = [r for r in rec.get("trip_days") or [] if r.get("date") == "stay" and r.get("plan_id") and r.get("window")]
    if not rows:
        return []
    reg = plans.read_registry(root or config.ROOT)
    out = []
    for row in rows:
        plan = reg.get(row["plan_id"])
        if not plan:
            continue
        for q in plan_questions(plan):
            if q["kind"] != "snow_total" or [q["window"]["start_utc"], q["window"]["end_utc"]] != row["window"]:
                continue
            thr = config.load("tripwires")["gefs"]["hazards"].get("snow_lo")
            if thr is None or abs(float(thr) - q["line"]) > 1e-9:
                continue            # the stay row counts snow_lo; another line is another question
            have = get(q["id"], root)
            if have is None or have["question"]["window"] != q["window"] or have["question"]["place"] != q["place"]:
                (reframe if have else ensure)(q, root)
                have = get(q["id"], root)
            r = from_stay_row(row, rec.get("at_utc") or _utc(datetime.now(timezone.utc)))
            if r is None or _same((have or {}).get("current"), r):
                continue
            ok, _ = put(q["id"], r, root)
            if ok:
                out.append(q["id"])
    return out


# ---- plan-owned events and the briefing's record (step 3 3.1, last part) -------------------------------------------
# A trip's briefing asks the trip's own question: an event about the trip (same kind and line, at the trip's place,
# covering most of what is left of it) is framed with the question's own window. The briefing then writes its number,
# with the team's moves and the red team's bottom line, as that question's full-depth record, and the quick take
# quotes the current record. One number for the trip on the card, the push, the quick take and the briefing.

EVENT_KIND = {("snow_depth_new", "total"): "snow_total", ("precip_amount", "total"): "precip_total",
              ("ice_accretion", "total"): "ice_total", ("wind_gust", "max"): "gust_max",
              ("air_temperature", "min"): "temp_min", ("air_temperature", "max"): "temp_max"}


def _km(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def _ev_kind(ev: dict) -> str | None:
    return EVENT_KIND.get((ev.get("variable"), ev.get("statistic")))


def _same_place_line(ev: dict, q: dict, km: float) -> bool:
    th = ev.get("threshold") or {}
    pl = ev.get("place") or {}
    return (_ev_kind(ev) == q["kind"] and th.get("op") == q["op"]
            and abs(float(th.get("value", -1)) - q["line"]) < 1e-9
            and pl.get("lat") is not None and _km(pl["lat"], pl["lon"], q["place"]["lat"], q["place"]["lon"]) <= km)


def owner(ev: dict, qs: list[dict], now: datetime, cfg: dict | None = None) -> dict | None:
    """The plan question an event is about, or None. Same kind, line and place, and the event covers at least
    `snap.cover` of the plan window still ahead (from now, or the plan's start if later)."""
    c = (cfg or config.load("answers"))["snap"]
    try:
        e0, e1 = _parse(ev["window"]["start_utc"]), _parse(ev["window"]["end_utc"])
    except (KeyError, ValueError, TypeError):
        return None
    for q in qs:
        if not _same_place_line(ev, q, float(c["km"])):
            continue
        q0, q1 = _parse(q["window"]["start_utc"]), _parse(q["window"]["end_utc"])
        a = max(q0, now)
        if q1 <= a:
            continue
        overlap = (min(e1, q1) - max(e0, a)).total_seconds()
        if overlap / (q1 - a).total_seconds() >= float(c["cover"]) - 1e-9:
            return q
    return None


def _active_questions(plan_id: str | None, root: Path | None) -> list[dict]:
    from bb import plans
    try:
        reg = plans.read_registry(root or config.ROOT)
    except Exception:  # noqa: BLE001 - no registry: no plan owns anything
        return []
    ps = [reg[plan_id]] if plan_id and plan_id in reg else list(reg.values())
    return [q for p in ps for q in plan_questions(p)]


def snap(qdoc: dict, now: datetime, root: Path | None = None, qs: list[dict] | None = None) -> list[dict]:
    """Frame a case's trip events with their plan question's own window (in place). -> what changed, one entry
    per event: {"event", "question_id", "from": [start, end], "to": [start, end]}."""
    qs = _active_questions(qdoc.get("plan_id"), root) if qs is None else qs
    out = []
    for ev in qdoc.get("events") or []:
        q = owner(ev, qs, now)
        if q is None:
            continue
        old = [ev["window"]["start_utc"], ev["window"]["end_utc"]]
        new = [q["window"]["start_utc"], q["window"]["end_utc"]]
        if old != new:
            ev["window"]["start_utc"], ev["window"]["end_utc"] = new
        out.append({"event": ev["id"], "question_id": q["id"], "from": old, "to": new})
    return out


def start_when_asked(qdoc: dict) -> list[dict]:
    """A thunderstorm question asked after its window opened starts when it was asked (in place"""
    out, asked = [], qdoc.get("asked_utc")
    for ev in qdoc.get("events") or []:
        w = ev.get("window") or {}
        if ev.get("variable") == "thunderstorm" and asked and w.get("start_utc") and w["start_utc"] < asked < w["end_utc"]:
            out.append({"event": ev["id"], "from": w["start_utc"], "to": asked})
            w["start_utc"] = asked
    return out


def exact_owner(ev: dict, qs: list[dict]) -> dict | None:
    """The plan question an event asks exactly (same window, kind, line, place): the only events whose number
    becomes the question's record."""
    km = float(config.load("answers")["snap"]["km"])
    for q in qs:
        if _same_place_line(ev, q, km) and [ev["window"]["start_utc"], ev["window"]["end_utc"]] == \
                [q["window"]["start_utc"], q["window"]["end_utc"]]:
            return q
    return None


def from_briefing(qdoc: dict, assembled: dict, inputs: dict, now: datetime, run: str,
                  dissent: str | None = None, challenges: list[dict] | None = None) -> dict[str, dict]:
    """-> {event id: full-depth record} for each event that is a plan question and has a team number.
    Votes: the three ensembles (NOAA's members, the European and Canadian via Open-Meteo) with their runs, and the
    National Blend or WPC where it reached the window. Team: the moves as code applied them, the baseline before them,
    and the red team's bottom line."""
    cmap = config.load("events")["centres"]
    rows = {r["event"]: r for r in assembled.get("events") or []}
    out = {}
    for ev in qdoc.get("events") or []:
        r = rows.get(ev["id"]) or {}
        if r.get("p_team") is None or r.get("p_base") is None:      # the forecasters' own estimate is no model answer to keep
            continue
        entries = {}
        s = (inputs.get("snow") or {}).get(ev["id"])
        if s and s.get("p") is not None:
            entries["gefs"] = s
        for k, v in ((inputs.get("snow_families") or {}).get(ev["id"]) or {}).items():
            if v.get("p") is not None:
                entries[k] = v
        votes = {cmap.get(k, k): {"p": float(v["p"]), "run_utc": v["init_utc"], "members": v.get("n"),
                                  "product": v.get("product")}
                 for k, v in entries.items() if v.get("init_utc")}
        for k in ("nbm", "wpc"):
            e = (inputs.get(k) or {}).get(ev["id"])
            if e and e.get("p") is not None and (e.get("init_utc") or e.get("cycle_utc")):
                votes[k] = {"p": float(e["p"]), "run_utc": e.get("init_utc") or e.get("cycle_utc"),
                            "product": e.get("product")}
        runs = [v["run_utc"] for v in votes.values()]
        if not runs:
            continue
        moves = [{k: m.get(k) for k in ("seat", "form", "status", "p_alone", "why") if m.get(k) is not None}
                 for m in r.get("moves") or []]
        derived = [{"id": f"alone:{k}", "measures": f"{LABELS.get(k, k)}: chance of the same event", "p": v["p"]}
                   for k, v in votes.items() if k in LABELS]
        derived.append({"id": "baseline", "measures": "The models' number before the forecasters' moves",
                        "p": float(r["p_base"])})
        if challenges:                     # C3 (JC-S3-20): a forecaster said "drop this source"
            from bb import challenge
            ens = {k: v["p"] for k, v in votes.items() if k in challenge.ENSEMBLES}
            shorts = [v["p"] for k, v in votes.items() if k in ("nbm", "wpc")]
            w = challenge.derived(ens, sum(shorts) / len(shorts) if shorts else None, challenges, ev["id"])
            if w:
                derived.append(w)
        out[ev["id"]] = {
            "headline": {"p": float(r["p_team"]), "amount": pooled_amount(entries), "window": None,
                         "basis": "team"},
            "derived": derived, "votes": votes,
            "team": {"case": qdoc.get("case"), "run": run, "p_base": float(r["p_base"]), "moves": moves,
                     "dissent": [{"seat": "red-team", "text": dissent[:600]}] if dissent else []},
            "depth": "full", "inputs_utc": max(runs), "issued_utc": _utc(now), "good_until_utc": None,
            "gaps": list(r.get("gaps") or [])}
    return out


def memo_challenges(rdir: Path) -> list[dict]:
    from bb import challenge
    return challenge.from_run(rdir)


def write_briefing(case: str, run: str, now: datetime | None = None, root: Path | None = None) -> list[str]:
    """After a published briefing: put its full records for the plan questions it asked. -> question ids written."""
    root = root or config.ROOT
    now = now or datetime.now(timezone.utc)
    rdir = root / "cases" / case / "runs" / run
    try:
        qdoc = json.loads((root / "cases" / case / "question.json").read_text())
        assembled = json.loads((rdir / "assembled.json").read_text())
        inputs = json.loads((rdir / "baseline_inputs.json").read_text())
    except (OSError, ValueError):
        return []
    try:
        dissent = json.loads((rdir / "challenge" / "red-team.json").read_text()).get("bottom_line")
    except (OSError, ValueError, AttributeError):
        dissent = None
    qs = _active_questions(qdoc.get("plan_id"), root)
    recs = from_briefing(qdoc, assembled, inputs, now, run, dissent, memo_challenges(rdir))
    out = []
    for ev in qdoc.get("events") or []:
        q = exact_owner(ev, qs)
        if q is None or ev["id"] not in recs:
            continue
        have = get(q["id"], root)
        if have is None or have["question"]["window"] != q["window"] or have["question"]["place"] != q["place"]:
            (reframe if have else ensure)(q, root)
        ok, _ = put(q["id"], recs[ev["id"]], root)
        if ok:
            out.append(q["id"])
    return out


def quoted(ev: dict, now: datetime, root: Path | None = None, qs: list[dict] | None = None) -> dict | None:
    """The current record the quick take quotes for an event that is a plan question, when it is fresh enough
    (config answers.quick.max_age_h). -> {"question_id", "answer_id", "p", "shown", "depth", "issued_utc",
    "amount"} or None."""
    qs = _active_questions(None, root) if qs is None else qs
    q = exact_owner(ev, qs)
    if q is None:
        return None
    cur = (get(q["id"], root) or {}).get("current")
    if not cur or cur["headline"].get("p") is None:
        return None
    age_h = (now - _parse(cur["issued_utc"])).total_seconds() / 3600
    if age_h > float(config.load("answers")["quick"]["max_age_h"]):
        return None
    return {"question_id": q["id"], "answer_id": cur["answer_id"], "p": cur["headline"]["p"],
            "shown": cur["shown"]["p"], "depth": cur["depth"], "issued_utc": cur["issued_utc"],
            "amount": cur["headline"].get("amount")}


def main(argv: list[str] | None = None) -> int:
    """python -m bb.answers snap FILE        frame a question file's trip events as the trip's own question
       python -m bb.answers briefing --case C --run R   write a published briefing's records"""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m bb.answers")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snap")
    s.add_argument("file")
    b = sub.add_parser("briefing")
    b.add_argument("--case", required=True)
    b.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    if a.cmd == "snap":
        p = Path(a.file)
        try:
            doc = json.loads(p.read_text())
        except (OSError, ValueError) as e:
            print(json.dumps({"ok": False, "error": str(e)}))
            return 1
        from bb import asked
        his = asked.include(doc, now)
        changed = snap(doc, now)
        late = start_when_asked(doc)
        if his or late or any(c["from"] != c["to"] for c in changed):
            p.write_text(json.dumps(doc, indent=1) + "\n")
        print(json.dumps({"ok": True, "trip_events": changed} | ({"he_asked": his} if his else {}) | ({"started_when_asked": late} if late else {})))
        return 0
    print(json.dumps({"ok": True, "written": write_briefing(a.case, a.run, now)}))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
