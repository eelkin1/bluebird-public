"""The starter draft and the helpers the fact sheet uses (desk reliability segments 10-11; level BQ
segment 3, JC-116).

Until BQ the skeleton was a nine-part form with about fifteen <<WRITE: ...>> slots and code-written
lines in fixed places. Both live briefings scored 3/5 for reading like that form. Now code writes a
starter: the title, one slot above the fold, the fold (`## Details`), one slot below it, plus the
few lines code must keep ("Changed:" when the quick take pointed the other way; the WeatherNext
attribution). The Chief writes both slots freely from `factsheet.md` (bb/factsheet.py, which reuses
the basis, NWS, CPC and WeatherNext helpers here) to `knowledge/good-briefing.md`. `bb lint`
refuses a slot left behind and a code line removed.

    build(case_id, run_id, wn3_ref=None, partial_gaps=(), words_only=False) -> (text, code_lines)
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import case as bbcase
from bb import config
from bb.render import display_pct

SLOT = re.compile(r"<<WRITE:[^>]*>>|<<|>>")


# Plain reasons for "WeatherNext 3 is not in the team number" (gap texts from bb.baseline).
WN3_WHY = (("off in config", "it is switched off for now"),
           ("not tested for", "it has been tested only on winter overnight lows at the airport"),
           ("outside the cold season", "it was tested only in the cold season, 1 December to 15 March"),
           ("no hourly percentiles", "its forecast for this window has no hourly detail to test"),
           ("did not enter", "it did not earn a place in the test for this kind of night"),
           ("beyond the tested range", "this far ahead is past what it was tested on"))

SOURCE_NAMES = {"GEPS": "the Canadian ensemble (GEPS)", "GEFS": "the American ensemble (GEFS)",
                "ECMWF": "the European ensemble (ECMWF)", "NBM": "the National Blend of Models",
                "WPC": "the Weather Prediction Center's odds", "HRRR": "the HRRR short-range model"}


def slot(what: str) -> str:
    return f"<<WRITE: {what}>>"


def ref(path: str, fmt: str) -> str:
    return "{{ref:" + path + "|" + fmt + "}}"


def seat_title(seat: str) -> str:
    return " ".join(w.capitalize() for w in seat.split("-"))


def _et_clock(utc: str | None) -> str | None:
    """'the 1 am run'-style Eastern clock time with weekday, from a UTC stamp."""
    if not utc:
        return None
    from zoneinfo import ZoneInfo
    t = datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
    h = t.strftime("%I").lstrip("0")
    return f"{t:%a} {t.day} {t:%b} {h}{t.strftime(':%M') if t.minute else ''} {t.strftime('%p').lower()} ET"


def _has_typed_number(text: str) -> bool:
    from bb import lint
    return bool(lint.bare_digits(text))


def _load(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _wn3(case_id: str, wn3_ref: str | None) -> tuple[dict, str | None]:
    """{event id: (index, row)} and the attribution sentence from the case's bb wn3 event record."""
    if not wn3_ref:
        return {}, None
    rec = _load(bbcase.case_path(case_id) / "data" / f"{wn3_ref}.json")
    if not rec or rec.get("command") != "bb wn3 event":
        return {}, None
    rows = rec.get("data", {}).get("events", [])
    return {r["event"]: (i, r) for i, r in enumerate(rows)}, rec["data"].get("attribution")


def _wn3_reach(case_id: str, wn3_ref: str | None) -> list[tuple[int, dict]]:
    """[(index, row)] for each low or high whose window WeatherNext 3 covers only in part (bb.desk wn3_nights); one per place and kind."""
    rec = _load(bbcase.case_path(case_id) / "data" / f"{wn3_ref}.json") if wn3_ref else None
    out, seen = [], set()
    for i, r in enumerate(((rec or {}).get("data") or {}).get("reach") or []):
        if (r["place"], r["kind"]) not in seen:
            seen.add((r["place"], r["kind"]))
            out.append((i, r))
    return out


def _day(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return f"{d:%a} {d.day} {d:%b}"


def _wn3_lines(wn3_ref: str | None, reach: list[tuple[int, dict]], evs: list[str], base: dict) -> list[str]:
    """What Google's WeatherNext says, in code's words, so no briefing leaves it out (rule B-6"""
    out = []
    for i, r in reach:
        n, far = r["nights"], r["far"]
        at = f"{wn3_ref}.reach.{i}.nights.{far}"
        name = re.sub(r"\s*\([^)]*\)", "", (config.load("places")["places"].get(r["place"]) or {}).get("name") or r["place"])
        out.append(f"Google's WeatherNext 3 reaches {_day(n[-1]['date'])}. Its {'lowest low' if r['kind'] == 'temp_min' else 'highest high'} at {name} by then is "
                   f"{ref(at + '.p50_k', 'degF')} on {_day(n[far]['date'])}, with a range of {ref(at + '.p10_k', 'degF')} to {ref(at + '.p90_k', 'degF')} "
                   f"(run {_et_clock(r['init_utc'])}). It isn't counted in the number.")
    side = [e for e in evs if (((base.get(e) or {}).get("snow_beside") or {}).get("google") or {}).get("p") is not None]
    if side:
        out.append("Google's WeatherNext 2, to compare and not counted: " + "; ".join(
            f"{ref(f'q-{e}.line', 'line')}, {ref(f'base-{e}.snow_beside.google.p', 'pctword')}" for e in side) + ".")
    return out


def _wn_apart(evs: list[str], base: dict, asm: dict) -> list[str]:
    """"""
    pts, out = float(config.load("tripwires")["watch"]["push"]["changed_points"]), []
    for e in evs:
        g, p = (((base.get(e) or {}).get("snow_beside") or {}).get("google") or {}).get("p"), (asm.get(e) or {}).get("p_team")
        if g is not None and p is not None and abs(display_pct(float(g)) - display_pct(float(p))) >= pts:
            out.append(e)
    return out


def _wn3_why(gaps: list[str]) -> str:
    for g in gaps:
        if g.startswith("wn3 vote:"):
            for key, plain in WN3_WHY:
                if key in g:
                    return plain
    return "it has not been tested for this kind of question"


def _left_out(basis: str, votes: dict | None) -> str | None:
    """Which of the three ensembles isn't in the average, in one sentence (JC-AT-8): the reader is told by code, every time."""
    if not basis.startswith(("snow_members", "precip_members", "gust_families")) or (not votes and basis.startswith("gust")):
        return None
    votes = votes or {"noaa": None}          # no blend at all: the American ensemble stood alone
    names = {"noaa": "American", "ecmwf": "European", "canada": "Canadian"}
    gone = [k for k in names if k not in votes]
    if not gone:
        return None
    if gone == ["canada"] and basis.startswith("gust_families"):
        return "The Canadian ensemble is missing from this number, because its free files carry no gusts."
    who = " and ".join(names[k] for k in gone)
    many = len(gone) > 1
    return (f"The {who} ensemble{'s are' if many else ' is'} missing from this number, because no usable numbers came from "
            f"{'them' if many else 'it'} for this window.")


def _basis_lines(eid: str, b: dict) -> list[str]:
    basis = b.get("basis") or ""
    out = []
    if basis.startswith("snow_members") and b.get("snow_members_n"):
        line = (f"Baseline: the share of the American ensemble's {ref(f'base-{eid}.snow_members_n', 'count')} "
                "members that give this much snow, worked out from each member's precipitation and how "
                "much of it falls as snow, at the usual ten-to-one ratio of snow to water")
        out.append(line + ".")
    bl = b.get("snow_blend") or {}
    if bl.get("votes") and (basis.startswith("snow_members") or basis.startswith("precip_members")):
        names = {"ecmwf": "European", "canada": "Canadian"}
        others = [f"the {names.get(k, k)} ensemble's {ref(f'base-{eid}.snow_blend.votes.{k}', 'pct')}"
                  for k in bl["votes"] if k != "noaa"]
        out.append(f"That share is averaged, one equal vote each, with {' and '.join(others)} at this spot; the "
                   f"American ensemble alone gave {ref(f'base-{eid}.snow_blend.p_gefs', 'pct')}. Averaging them "
                   "is new and has not been tested against past storms.")
    short = [n for k, n in (("nbm", "the National Blend's"), ("wpc", "WPC's")) if f"+{k}" in basis]
    if short and (basis.startswith("snow_members") or basis.startswith("precip_members")
                  or basis.startswith("gust_families")):
        out.append(f"Close in, {' and '.join(short)} odds reach this window, so they count for half the number and "
                   "the ensembles for the other half.")
    if (b.get("snow_beside") or {}).get("google"):
        out.append(f"Google's WeatherNext 2 gives this {ref(f'base-{eid}.snow_beside.google.p', 'pct')}; it is here to compare "
                   "and isn't counted.")
    if basis.startswith("gust_families") and bl.get("votes"):
        names = {"noaa": "American", "ecmwf": "European", "canada": "Canadian"}
        parts = [f"the {names.get(k, k)} {ref(f'base-{eid}.snow_blend.votes.{k}', 'pct')}" for k in bl["votes"]]
        out.insert(0, f"Baseline: the share of each ensemble's members with gusts this strong at their own model "
                      f"steps, one equal vote each ({', '.join(parts)}). This is new and has not been tested.")
    left = _left_out(basis, bl.get("votes"))
    if left:
        out.append(left)
    if basis == "snow_members+history":
        out.append(f"This number joins two pieces: the members up to "
                   f"{_et_clock(b.get('snow_split_end_utc')) or 'the end of their reach'} at "
                   f"{ref(f'base-{eid}.p_snow_members_part', 'pct')}, and past years for the rest, where it "
                   f"happened in {ref(f'base-{eid}.history_rest_hits', 'count')} of the last "
                   f"{ref(f'base-{eid}.history_rest_years', 'count')} years.")
    if basis.startswith("precip_members") and b.get("snow_members_n"):
        line = (f"Baseline: the share of the American ensemble's {ref(f'base-{eid}.snow_members_n', 'count')} "
                "members whose total (rain plus melted snow) over the window reaches this amount")
        if basis == "precip_members+nbm":
            line += ", averaged with the National Blend's odds"
        out.append(line + ".")
        if b.get("members_total_p50_m") is not None:
            out.append(f"Most members give between {ref(f'base-{eid}.members_total_p10_m', 'in')} and "
                       f"{ref(f'base-{eid}.members_total_p90_m', 'in')}, with "
                       f"{ref(f'base-{eid}.members_total_p50_m', 'in')} in the middle.")
    if basis == "members" or basis == "members+nbm":
        line = "Baseline: the share of ensemble members that reach it"
        if basis == "members+nbm":
            line += ", averaged with the National Blend of Models"
        out.append(line + ".")
    if basis == "members+history":
        out.append(f"This number joins two pieces: the ensemble members up to {_et_clock(b.get('snow_split_end_utc')) or 'the end of their reach'} at "
                   f"{ref(f'base-{eid}.p_raw', 'pct')}, and past years for the days after, where it happened in "
                   f"{ref(f'base-{eid}.history_rest_hits', 'count')} of the last {ref(f'base-{eid}.history_rest_years', 'count')} years.")
    if basis == "history":
        out.append("No model reaches these dates yet, so the number is history alone, and the team's "
                   "arguments can't move it.")
    if b.get("p_history") is not None and b.get("history_years"):
        out.append(f"In a typical year: it happened in {ref(f'base-{eid}.history_hits', 'count')} of the last "
                   f"{ref(f'base-{eid}.history_years', 'count')} years on these dates (airport records).")
    d = b.get("history_days")
    if d:
        at, low = f"base-{eid}.history_days", b.get("kind") == "temp_min"
        out.append(f"{ref(f'q-{eid}.line', 'line')} came on {ref(at + '.typical', 'count')} of these {ref(at + '.days', 'count')} days in a typical one of the last "
                   f"{ref(at + '.years', 'count')} years, {ref(at + '.fewest', 'count')} in the year with the fewest and {ref(at + '.most', 'count')} in the year "
                   f"with the most. The typical {'low' if low else 'high'} was {ref(at + '.typical_k', 'degF')}.")
        out.append("How often it was that many: " + "; ".join(
            f"at least {ref(f'{at}.at_least.{i}.days', 'count')} days in {ref(f'{at}.at_least.{i}.years', 'count')} years" for i in range(len(d["at_least"]))) + ".")
    return out


def _move_line(eid: str, n: int, m: dict) -> str:
    size = ""
    if m.get("delta_k") is not None:
        size = f" → shifts the temperature {ref(f'asm-{eid}.moves.{n}.delta_k', 'degFdelta')}"
    elif m.get("shift_s") is not None:
        size = f" → shifts the timing by {ref(f'asm-{eid}.moves.{n}.shift_s', 'hours')}"
    alone = ""
    if m.get("p_alone") is not None:
        alone = f" → on its own that makes it {ref(f'asm-{eid}.moves.{n}.p_alone', 'pctword')}"
    verdict = "*Accepted.*" if m.get("accepted") else f"*Not accepted:* {slot('the reason, in plain words')}"
    rt = m.get("red_team")
    rt_line = f" Red Team: {rt}." if rt else ""
    return (f"- **{seat_title(m['seat'])}:** {slot('the mechanism in plain words, one clause')}"
            f"{size}{alone}. {verdict}{rt_line}")


def _gut_seats(rdir: Path, eid: str) -> list[str]:
    """Seats whose newest memo gives a judgment on this event (the order refs resolve them)."""
    seats = set()
    for rnd in ("r2", "r1"):
        d = rdir / "memos" / rnd
        if d.is_dir():
            seats |= {p.stem for p in d.glob("*.json")}
    ch = rdir / "challenge"
    if ch.is_dir():
        seats |= {p.stem for p in ch.glob("*.json") if p.stem not in ("challenge",)}
    out = []
    for s in sorted(seats):
        for p in (rdir / "memos" / "r2" / f"{s}.json", rdir / "memos" / "r1" / f"{s}.json", ch / f"{s}.json"):
            memo = _load(p)
            if memo is None:
                continue
            if any(e.get("id") == eid and (e.get("judgment") or {}).get("p") is not None
                   for e in memo.get("events", [])):
                out.append(s)
            break
    return out


def _official(case_id: str, official_ref: str | None) -> dict:
    if not official_ref:
        return {}
    rec = _load(bbcase.case_path(case_id) / "data" / f"{official_ref}.json")
    return rec.get("data", {}) if rec and rec.get("command") == "bb official" else {}


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _nws_lines(official_ref: str | None, off: dict, ej: dict, used: set | None = None) -> list[str]:
    """Words-only events: the NWS periods that overlap the event's window, by ref only."""
    periods = (off.get("forecast") or {}).get("periods") or []
    w = ej.get("window") or {}
    if not periods or not w.get("start_utc"):
        return []
    a, b = _t(w["start_utc"]), _t(w["end_utc"])
    temp = ej.get("variable") == "air_temperature"
    out, seen = [], False
    for i, p in enumerate(periods):
        if not (_t(p["start"]) < b and _t(p["end"]) > a):
            continue
        if used is not None and i in used:
            seen = True
            continue
        if used is not None:
            used.add(i)
        bits = []
        if p.get("pop") is not None:
            bits.append(f"chance of rain or snow {ref(f'{official_ref}.forecast.periods.{i}.pop', 'pct')}")
        if temp and p.get("temperature_k") is not None:
            word = "high" if p.get("daytime") else "low"
            bits.append(f"{word} {ref(f'{official_ref}.forecast.periods.{i}.temperature_k', 'degF')}")
        if bits and not _has_typed_number(p["name"]):
            out.append(f"National Weather Service forecast for {p['name']}: " + ", ".join(bits) + ".")
    if seen and not out:
        out.append("The National Weather Service periods for these dates are listed above.")
    return out[:6]


CPC_NAMES = {"d6_10": "6-10 day outlook", "d8_14": "8-14 day outlook", "monthly": "monthly outlook"}
CPC_CAT = {"above": "above normal", "below": "below normal", "near": "near normal"}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")


def _cpc_dates(row: dict) -> str:
    if row.get("start") and row.get("end"):
        a, b = datetime.fromisoformat(row["start"]), datetime.fromisoformat(row["end"])
        return f"{a.day} {a:%b} to {b.day} {b:%b}"
    v = (row.get("valid") or "").split()
    for m in MONTHS:
        if v and m.lower().startswith(v[0].lower()[:3]):
            return f"the month of {m}"
    return "its period"


def _cpc_lines(official_ref: str | None, off: dict) -> list[str]:
    cpc = off.get("cpc") or {}
    out = []
    for name in ("d6_10", "d8_14", "monthly"):
        rows = cpc.get(name) or {}
        bits, dates = [], None
        for var, label in (("temperature", "temperature"), ("precipitation", "precipitation")):
            r = rows.get(var)
            if not r:
                continue
            dates = dates or _cpc_dates(r)
            cat = CPC_CAT.get((r.get("category") or "").lower())
            if cat and r.get("p") is not None:
                bits.append(f"{label} leans {cat} ({ref(f'{official_ref}.cpc.{name}.{var}.p', 'pct')} chance)")
            else:
                bits.append(f"{label} equal chances")
        if bits:
            out.append(f"- Climate Prediction Center {CPC_NAMES[name]} ({dates}): " + "; ".join(bits) + ".")
    return out


def quick_record(case_id: str) -> tuple[str, dict] | None:
    """(ref, record) of the case's newest `bb pull --quick` record, or None."""
    d = bbcase.case_path(case_id) / "data"
    recs = [(f.stem, r) for f, r in ((f, _load(f)) for f in sorted(d.glob("*.json")))
            if r and r.get("command") == "bb pull --quick"] if d.is_dir() else []
    return max(recs, key=lambda x: x[1].get("retrieved_utc", "")) if recs else None


def quick_number(case_id: str, eid: str) -> tuple[str, float] | None:
    """(placeholder path, p) of the quick take's number for this event, or None."""
    qr = quick_record(case_id)
    if not qr:
        return None
    for i, e in enumerate(qr[1]["data"].get("events", [])):
        if e.get("event") == eid and e.get("p") is not None:
            return f"{qr[0]}.events.{i}.p", e["p"]
    return None


def _quick_said(case_id: str, path: str) -> bool:
    """"""
    traces = [t for t in map(_load, (bbcase.case_path(case_id) / "runs").glob("i*/quick_trace.json")) if t is not None]
    return not traces or any(x.get("ref") == path for t in traces for x in t)


def _quick_changed(case_id: str, eid: str, a: dict) -> bool:
    """True when the quick take showed a number for this event and the team's displayed word differs
    from it (level BQ segment 6, fix B5: "Changed:" whenever the answer differs, not only across
    even odds)."""
    from bb import render
    q = quick_number(case_id, eid)
    if q is None or a.get("p_team") is None:
        return False
    if not _quick_said(case_id, q[0]):
        return False
    return render.word(render.display_pct(q[1])) != render.word(render.display_pct(a["p_team"]))


def next_cycle_arrival(now: datetime, cfg: dict | None = None) -> datetime:
    """When the next ensemble cycle after `now` arrives (cycle hour + arrival lag)."""
    cfg = cfg or config.load("events")["skeleton"]
    lag = timedelta(hours=float(cfg["cycle_arrival_h"]))
    day = now.replace(minute=0, second=0, microsecond=0, hour=0)
    for d in range(3):
        for h in sorted(cfg["cycle_hours_utc"]):
            t = day + timedelta(days=d, hours=int(h)) + lag
            if t > now:
                return t
    raise ValueError("no cycle found")


def _check_back(q: dict, now: datetime) -> str:
    """"""
    cfg = config.load("events")["skeleton"]
    t = next_cycle_arrival(now, cfg)
    starts = [x for x in (_t(e["window"]["start_utc"]) for e in q["events"]
                          if (e.get("window") or {}).get("start_utc")) if x > now]
    if starts and t >= min(starts):
        return f"Check back before it starts, {bbcase.when(min(starts).strftime('%Y-%m-%dT%H:%M:%SZ'), now)}."
    return (f"Check back by {bbcase.when(t.strftime('%Y-%m-%dT%H:%M:%SZ'), now)}, when the next ensemble "
            "runs arrive.")


def event_class(ev: dict) -> str | None:
    """storm, road, wind, rain, cold or heat, from the event's variable and line (config/events.yaml skeleton.act)."""
    th = ev.get("threshold") or {}
    v, cold = th.get("value"), str(th.get("op", ">=")).startswith("<")
    if v is None:
        return None
    for c in config.load("events")["skeleton"]["act"]["classes"]:
        if c["variable"] != ev.get("variable"):
            continue
        if ("below" in c and cold and c.get("above", 0.0) <= v <= c["below"] + 1e-6) or ("at" in c and not cold and v >= c["at"] - 1e-6):
            return c["class"]
    return None


def advice(events: list[tuple[dict, float | None]], plan_type: str | None = None) -> dict | None:
    """"""
    numbered = [i for i, (_, p) in enumerate(events) if p is not None]
    if not numbered:
        return None
    cfg = config.load("events")["skeleton"]["act"]
    levels = config.load("preferences")["act_at"]
    rules = cfg["rules"].get(plan_type or "none") or cfg["rules"]["none"]
    over: list[int] = []
    first = None
    for r in rules:
        hit = [i for i in numbered if event_class(events[i][0]) in r["for"] and events[i][1] >= levels[r["level"]] - 1e-9]
        if hit and first is None:
            lead = max(hit, key=lambda i: (events[i][1], -i))
            first = {"act": True, "do": r["low"] if "low" in r and events[lead][1] < 0.5 else r["do"], "lead": lead}
        over += [i for i in hit if i not in over]
    if first:
        return first | {"over": over}
    # nothing to say about a line no class covers, nor "no need to change your plan" beside a likely hazard with no rule
    ruled = {c for r in rules for c in r["for"]}
    known = any(event_class(events[i][0]) for i in numbered) and not any(
        events[i][1] >= 0.5 and event_class(events[i][0]) and event_class(events[i][0]) not in ruled for i in numbered)
    return {"act": False, "do": cfg["none"]["plan" if plan_type else "other"] if known else "", "lead": numbered[0],
            "over": []}


def _call_line(q: dict, probs: dict[str, float | None], now: datetime) -> str | None:
    """'Allow extra time on the roads."""
    kind = q.get("plan_type") or ("trip" if q.get("plan_id") else None)
    a = advice([(e, probs.get(e.get("id"))) for e in q["events"]], kind)
    return None if a is None else f"{a['do']} {_check_back(q, now)}".strip()


FOLD = "## Details"
# bb.challenge.NAMES, repeated here so this K-ville-path module imports nothing new (ops/policy/kville_path.txt)
DROP_NAMES = {"noaa": "the American ensemble", "ecmwf": "the European ensemble", "canada": "the Canadian ensemble",
              "nbm": "the National Blend", "wpc": "WPC"}


_COUNT = {2: "Two", 3: "Three", 4: "Four", 5: "Five"}


QUIET_LINE = ("A smaller team wrote this one: you have no plan in the next few days and none of the odds is a close "
              "call. Ask for a full briefing if you want everyone on it.")


def _who_thinks(seats: list[str]) -> str:
    """"""
    if len(seats) == 1:
        return "The " + seats[0].replace("-", " ").title() + " thinks"
    if len(seats) > 1:
        return f"{_COUNT.get(len(seats), str(len(seats)))} forecasters think"
    return "The forecasters think"


def _failure(rdir: Path) -> dict | None:
    """The one way it could fail that the briefing names (bb.failsigns; only with the forecasters' new jobs on)."""
    x = ((_load(rdir / "failures.json") or {}).get("failures") or [None])[0]
    if not x:
        return None
    plain = lambda s: re.sub(r"\b(?>\d+(?:[.,:]\d+)*)(?!\s*[ap]m\b)", "[n]", re.sub(r"[<>{}|]", "", s or "")).strip().rstrip(".")  # noqa: E731
    ask = f"in one or two plain sentences, how the forecast could fail ({seat_title(x['seat'])}: {plain(x['how'])})"
    if x.get("do"):
        ask += f", and what he should do if it starts to ({plain(x['do'])})"
    return {"slot": ask + ("; code names the first sign after it" if x.get("line") else "; name the first thing he would notice, in words"), "sign": bool(x.get("line"))}


def _flood(rdir: Path) -> str | None:
    """'major flooding on the Example River' from the run's ground.md (bb.ground.WORST; read as text, so this K-ville-path module imports nothing new)."""
    try:
        m = re.search(r"^\*\*The worst the Weather Service says[^*]*\*\* ([^.<>{}|\d]+)\.", (rdir / "ground.md").read_text(), re.M)
    except (OSError, ValueError):
        return None
    return m.group(1) if m else None


def build(case_id: str, run_id: str, wn3_ref: str | None = None, partial_gaps: list[str] | tuple = (),
          words_only: bool = False, official_ref: str | None = None,
          now: datetime | None = None) -> tuple[str, list[str]]:
    """The starter draft (level BQ segment 3, JC-116): a title, the space above the fold, the fold, and
    the space below it. The Chief writes both spaces freely from factsheet.md to
    knowledge/good-briefing.md. Code keeps only the lines it must: the title (when it has no typed
    number), "Changed:" when the quick take pointed the other way, the fold, and the WeatherNext
    attribution when the case has WeatherNext numbers. Returns (text, the lines code wrote)."""
    rdir = bbcase.run_dir(case_id, run_id)
    q = json.loads((bbcase.case_path(case_id) / "question.json").read_text())
    asm = {e["event"]: e for e in (_load(rdir / "assembled.json") or {}).get("events", [])}
    wn3, attribution = _wn3(case_id, wn3_ref)
    reach = _wn3_reach(case_id, wn3_ref)
    evs = [e["id"] for e in q["events"]]
    numbered = [e for e in evs if (asm.get(e) or {}).get("p_team") is not None]
    head = numbered[0] if numbered else None
    code: list[str] = []

    def c(line: str) -> str:
        code.append(line)
        return line

    title = q.get("question", "").strip().rstrip("?") + "?" if q.get("question") else ""
    title = title[:1].upper() + title[1:]
    lines = [c(f"# {title}") if title and not _has_typed_number(title)
             else "# " + slot("the question in a few words, no typed numbers"), ""]
    moved = next((e for e in numbered if _quick_changed(case_id, e, asm.get(e) or {})), None)
    after: list[str] = []       # code's lines that follow the answer
    if moved:
        qref = quick_number(case_id, moved)[0]
        note = [c(f"Changed from the quick take, which put {ref(f'q-{moved}.line', 'line')} at {ref(qref, 'pctword')}:") + " "
                  + slot("what changed and why, in a few plain words" + ("" if moved == head else
                                                                          f", naming the {moved} question in plain words")), ""]
        if moved == head:
            lines += note
        else:
            after += note
    for e in numbered:                  # C3 (JC-S3-20): a forecaster said "drop this source"; code shows both numbers
        w = (asm.get(e) or {}).get("without")
        if not w or (asm.get(e) or {}).get("p_base") is None:
            continue
        if display_pct(float(w["p"])) == display_pct(float(asm[e]["p_base"])):
            continue
        names = [DROP_NAMES.get(s, s) for s in w.get("dropped") or []]
        them = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else "them"
        after += [c(f"The computer models put {ref(f'q-{e}.line', 'line')} at {ref(f'asm-{e}.p_base', 'pctword')}. {_who_thinks(w.get('seats') or [])} that is "
                    f"{'too high' if float(w['p']) < float(asm[e]['p_base']) else 'too low'}:") + " "
                  + slot("why, in the forecasters' plain words" + ("" if e == head else f", naming the {e} question"))
                  + " " + c(f"Without {them}, {ref(f'q-{e}.line', 'line')} is {ref(f'asm-{e}.without.p', 'pctword')}."), ""]
    fail = _failure(rdir)
    if fail:
        after += [c("**How this could go wrong:**") + " " + slot(fail["slot"]) + (" " + c(f"The first sign would be {ref('fail-0.sign', 'line')}.") if fail["sign"] else ""), ""]
    first_unnumbered = bool(head) and evs[0] != head
    top = ("above the fold, for his phone: the answer to his question as he asked it, "
           + (f"first answering {evs[0]} plainly in words, then the nearest number, "
              f"{ref(f'asm-{head}.p_team', 'pctword')} for {head}, as the headline, naming {ref(f'q-{head}.line', 'line')}; " if first_unnumbered else
              f"with the team number {ref(f'asm-{head}.p_team', 'pctword')} as the headline, naming {ref(f'q-{head}.line', 'line')}; " if head else
              "plainly, in words; ")
           + "why in two to four plain sentences; " + ("" if fail else "what would change it and when (his time zone too); ")
           + "what to do only if a plan of his depends on it")
    flood = _flood(rdir)
    if flood:
        top += f"; if flooded roads or rivers come up, how bad the Weather Service expects it, in its own word ({flood})"
    if partial_gaps:
        top += "; one plain sentence on missing data only if it matters to the answer (" + \
               "; ".join(partial_gaps)[:200] + ")"
    lines += [slot(top), "", *after, c(FOLD), "",
              slot("below the fold, for when he wants more: the scenarios, the team's argument and dissent, "
                   "the model reference, the other sources with their run times, and any gaps")]
    if (_load(rdir / "staff.json") or {}).get("quiet"):       # step 4 Q3: say so when fewer forecasters met
        lines += ["", c(QUIET_LINE)]
    base = {e["event"]: e for e in (_load(rdir / "baseline.json") or {}).get("events", [])}
    apart = _wn_apart(evs, base, asm)
    for line in _wn3_lines(wn3_ref, reach, evs, base):
        why = " " + slot(f"one plain sentence, no numbers, on why WeatherNext is so far from the team on {' and '.join(apart)} and whether it matters; if nobody "
                         "knows why, say that") if apart and "WeatherNext 2" in line else ""
        lines += ["", c(line) + why]
    if (wn3 or reach) and attribution:
        lines += ["", c(attribution)]
    return "\n".join(lines) + "\n", code


def code_fragments(skeleton_text: str, min_len: int = 12) -> list[str]:
    """The pieces of each skeleton line that code wrote (the line minus its slots)."""
    out = []
    for line in skeleton_text.splitlines():
        for frag in SLOT.split(line):
            frag = frag.strip()
            if len(frag) >= min_len:
                out.append(frag)
    return out


def missing_code(draft: str, skeleton_text: str) -> list[str]:
    """Code-written pieces the draft no longer holds verbatim (segment 11)."""
    out = [f for f in code_fragments(skeleton_text) if f not in draft]
    if FOLD in skeleton_text.splitlines() and FOLD not in draft.splitlines():
        out.append(FOLD)                       # shorter than min_len, but the card splits on it
    return out


def stand_in_fill(text: str, words: str = "The team reads this in plain words.") -> str:
    """Rehearsals and tests only (no model): fill each slot with plain words, keeping the headline
    placeholder the top slot names, as a real Chief would."""
    def one(m):
        h = re.search(r"(\{\{ref:[^}]+\}\})(?: for E\d+,)? as the headline, naming (\{\{ref:[^}]+\}\})", m.group(0))
        return f"{words} {h.group(2)}: {h.group(1)}." if h else words
    return SLOT.sub(one, text)


def slots_left(text: str) -> list[str]:
    return [m.group(0) for m in SLOT.finditer(text)]


def write(case_id: str, run_id: str, **kw) -> Path:
    from bb.output import atomic_write
    rdir = bbcase.run_dir(case_id, run_id)
    text, _ = build(case_id, run_id, **kw)
    atomic_write(rdir / "draft.md", text.encode())
    atomic_write(rdir / "skeleton.md", text.encode())   # kept: segment 11 checks code lines survive
    from bb import factsheet                             # level BQ: the named numbers, beside the draft
    factsheet.write(case_id, run_id, **kw)
    return rdir / "draft.md"


if __name__ == "__main__":  # pragma: no cover - debugging aid
    import sys
    print(build(sys.argv[1], sys.argv[2])[0])
