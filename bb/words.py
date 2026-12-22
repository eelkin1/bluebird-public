"""Did its words come true? (step 4 P1 segments 4-5, JC-P1-4.) The odds are scored in bb.scoring; this scores the sentences.

- `dry`: "Saturday evening and Sunday should be dry".
- `start`, `stop`: "it should start around 5 am to 7 am and stop by about noon"; `mostly`: "mostly between 1 am and 7 am Monday".
- `amount`: "the total probably lands near an inch". Checked with the snow or rain the question itself was settled with.
- `move`: "often moves about 15 points". A usual move (one standard deviation), so going past it isn't wrong: about 1 in 3
  should. Recorded with the next briefing's number (`moved_points`, `past`), never as right or wrong.

    python -m bb.words check --run RUN        (check what is over and not written yet)
    python -m bb.words claims                 (every claim found, not checked)
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, events, grib, net, outcomes

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_DAY = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\b(?:'s)?"
_PART = r"(?:morning|afternoon|evening|night)"
DAYPART = re.compile(rf"\b(?:(?P<day>{_DAY})(?:\s+(?P<num>\d{{1,2}})(?:\s+(?P<mon>{'|'.join(MONTHS)})[a-z]*)?)?(?:\s+(?P<part>{_PART}))?"
                     rf"|(?P<rel>today|tonight|tomorrow|this (?:morning|afternoon|evening))(?:\s+(?P<relpart>{_PART}))?)(?:'s)?", re.I)
WET = re.compile(r"\b(snow|rain|showers?|flurries|drizzle|storm|it)\b", re.I)
NOT_DRY = re.compile(r"(?:, \w+)?\s+(?:shot|air|wind|west|east|north|south|slot|cold|runs?|side|one|american|european|canadian|spell|out|night|day|by (?!day))", re.I)
_CLOCK = r"(?:\d{1,2}(?::\d\d)?\s*(?:am|pm)?|noon|midnight|mid-?morning|mid-?afternoon)"
WINDOW = (rf"(?P<how>around|about|near|between|from|by|after|before|until)?\s*(?:about|around)?\s*(?P<a>{_CLOCK})"
          rf"(?:\s*(?:to|and|or|-|–)\s*(?:about |around )?(?P<b>{_CLOCK}))?")
VERBS = {"start": r"(?:start|begin|arrive|fill in|move in)s?", "stop": r"(?:end|stop|taper(?: off)?|wrap up|finish)(?:e?s)?",
         "mostly": r"(?:mostly|mainly)"}
TIMES = {k: re.compile(rf"\b{v}\s+{WINDOW}(?![\d%])", re.I) for k, v in VERBS.items()}
_NUM = {"half an": 0.5, "an": 1.0, "one": 1.0, "two": 2.0, "three": 3.0, "four": 4.0, "five": 5.0, "six": 6.0}
_N = r"(?:\d+(?:\.\d+)?|half an|an|one|two|three|four|five|six)"
AMOUNT = re.compile(rf"\b(?:(?P<coat>a (?:coating|dusting) to)(?: about| around)?|(?P<lo>{_N})\s*(?:inch(?:es)?\s*)?(?:to|-|–)|(?P<near>near|about|around))"
                    rf"\s*(?P<hi>{_N}) inch(?:es)?(?P<more> or (?:a (?:little|bit) )?more)?", re.I)
AMOUNT_SAYS = re.compile(r"\b(total|totals|lands?|expect|adds? up|accumulat\w*)\b", re.I)
MOVE = re.compile(r"\b(?:(?:often )?moves?(?: about| by about)?|could still move|could move)\s+(?P<n>\d{1,2})(?! ?(?:am|pm|:))(?: points?)?", re.I)
HEDGED = re.compile(r"(?:\b(?:could|might|may|unlikely|not|never)\b|n't\b)[^,;:]*$", re.I)      # "could end by noon" promises nothing
SKIP = re.compile(r"\bif\b|\bunless\b|\bwould\b", re.I)
WET_CODES = ("SN", "RA", "DZ", "PL", "FZ", "SG", "GS", "GR", "UP", "IC")


def cfg() -> dict:
    return config.load("claims")


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _utc(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----- finding the sentences -----------------------------------------------------------------------
def sentences(md: str) -> list[tuple[int, str]]:
    """"""
    out, skip = [], False
    for i, para in enumerate(re.split(r"\n(?=\s*[-*] )|\n\s*\n", md.split("\n## Details")[0])):
        plain = para.replace("**", "").strip()
        if plain.startswith("#"):
            continue
        head = plain.lower()
        if not plain.startswith(("-", "*")):
            skip = head.startswith("what would change")
        if skip:
            continue
        plain = re.sub(r"\b(St|Mt|Dr)\. ", r"\1 ", plain.lstrip("-* "))
        out += [(i, " ".join(s.split())) for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", plain) if s.strip()]
    return out


def _date_of(m: re.Match, made: datetime) -> date:
    """The day a phrase means: the first such weekday on or after the day it was written."""
    if m["rel"]:
        return made.date() + timedelta(days=1 if m["rel"].lower() == "tomorrow" else 0)
    ahead = (DAYS.index(m["day"][:3].lower()) - made.weekday()) % 7
    return made.date() + timedelta(days=ahead)


def _part_of(m: re.Match) -> str:
    rel = (m["rel"] or "").lower()
    part = (m["part"] or m["relpart"] or "").lower()
    return part or ("night" if rel == "tonight" else rel.split()[1] if rel.startswith("this ") else "day")


def _span(d: date, part: str, made: datetime) -> tuple[datetime, datetime]:
    a, b = cfg()["parts"][part]
    m = datetime(d.year, d.month, d.day, tzinfo=made.tzinfo)
    return m + timedelta(hours=a), m + timedelta(hours=b)


def dry_claims(s: str, made: datetime) -> list[tuple[datetime, datetime]]:
    out = []
    for hit in re.finditer(r"\bdry\b", s, re.I):
        after = s[hit.end():]
        if HEDGED.search(s[:hit.start()]):
            continue
        if NOT_DRY.match(after) or re.search(r"\b(?:not|roads?|n't)\s+(?:be |stay )?$", s[:hit.start()], re.I):
            continue
        named = re.match(r"(?:,? (?:and )?(?:cold|cool|mild|warm|quiet|calm|bright|sunny))?\s+", after)
        if named and (m := DAYPART.match(after, named.end())):          # "a dry, cold Friday night"
            out.append(_span(_date_of(m, made), _part_of(m), made))
            continue
        before = [m for m in DAYPART.finditer(s[:hit.start()])]
        if not before or hit.start() - before[-1].end() > 45 or re.search(r"\d+%|\bsnow|\brain", s[before[-1].end():hit.start()], re.I):
            continue
        run = [before[-1]]                               # "Saturday evening and Sunday", "Monday afternoon through Tuesday"
        for m in reversed(before[:-1]):
            if not re.fullmatch(r",?\s*(?:and|through|to|,)\s*", s[m.end():run[0].start()], re.I):
                break
            run.insert(0, m)
        if len(run) == 1 and _part_of(run[0]) == "day" and re.search(r"\bnight,? \(?$", s[:run[0].start()], re.I):
            out.append(_span(_date_of(run[0], made), "night", made))     # "the one cold night, Friday, is dry"
            continue
        spans = [_span(_date_of(m, made), "by day" if after.lower().startswith(" by day") and _part_of(m) == "day" else _part_of(m), made)
                 for m in run]
        if len(run) == 2 and re.search(r"through|to", s[run[0].end():run[1].start()], re.I):
            spans = [(spans[0][0], spans[1][1])]
        out += spans
    return [(max(a, made), b) for a, b in out if b > made]


def _clock(text: str, other: str | None) -> float:
    t = text.lower().replace(" ", "")
    named = {"noon": 12, "midnight": 24, "mid-morning": 10, "midmorning": 10, "mid-afternoon": 15, "midafternoon": 15}
    if t in named:
        return named[t]
    m = re.match(r"(\d{1,2})(?::(\d\d))?(am|pm)?", t)
    half = m[3] or (re.search(r"(am|pm)", other.lower())[1] if other and re.search(r"(am|pm)", other.lower()) else None)
    if half is None:
        raise ValueError(text)
    return int(m[1]) % 12 + (12 if half == "pm" else 0) + int(m[2] or 0) / 60


def time_claims(s: str, earlier: str, made: datetime) -> list[dict]:
    """[{kind, from, to}] in local time; `from` is None for "by noon"."""
    out = []
    if not WET.search(s):
        return out
    for kind, rx in TIMES.items():
        for m in rx.finditer(s):
            if (kind == "mostly" and not m["b"]) or HEDGED.search(s[:m.start()]):
                continue
            try:
                a = _clock(m["a"], m["b"])
                b = _clock(m["b"], None) if m["b"] else a
            except ValueError:
                continue
            if b < a:
                b += 24
            # the day named right after the hours, else the last one named before them
            named = DAYPART.match(s[m.end():].lstrip(" ,(").removeprefix("ET").lstrip()) or \
                next(reversed(list(DAYPART.finditer(earlier + " " + s[:m.start()]))), None)
            d = _date_of(named, made) if named else made.date()
            m0 = datetime(d.year, d.month, d.day, tzinfo=made.tzinfo)
            lo, hi = m0 + timedelta(hours=a), m0 + timedelta(hours=b)
            how = (m["how"] or "").lower()
            if not m["b"] and how in ("by", "before", "until"):
                lo = None
            elif not m["b"] and how == "after":          # "after 7 pm Sunday" names no end, so nothing can prove it wrong
                continue
            out.append({"kind": kind, "from": lo, "to": hi})
    return out


def amount_claims(s: str) -> list[tuple[float, float]]:
    """[(low, high)] in inches. "Near an inch" is half to one and a half times it."""
    if not AMOUNT_SAYS.search(s):
        return []
    num = lambda x: _NUM.get(x.lower()) or float(x)
    out = []
    for m in AMOUNT.finditer(s):
        if HEDGED.search(s[:m.start()]) or re.match(r"[^,;:]*\b(?:unlikely|not likely)\b", s[m.end():], re.I):
            continue
        hi = num(m["hi"])
        lo = 0.1 if m["coat"] else num(m["lo"]) if m["lo"] else hi / 2
        out.append((lo, hi * 1.5 if m["near"] or m["more"] else hi * 1.25))
    return out


def find(md: str, made: datetime) -> list[dict]:
    """Every claim in one briefing."""
    out, seen = [], set()
    text = sentences(md)
    for i, (para, s) in enumerate(text):
        if SKIP.search(s):
            continue
        earlier = " ".join(x for _, x in text[:i])
        got = [{"kind": "dry", "from": a, "to": b} for a, b in dry_claims(s, made)]
        got += time_claims(s, earlier, made)
        got += [{"kind": "amount", "low_in": a, "high_in": b} for a, b in amount_claims(s)]
        got += [{"kind": "move", "points": int(m["n"])} for m in MOVE.finditer(s)][:1]
        for g in got:
            key = json.dumps({k: str(v) for k, v in g.items()}, sort_keys=True)
            if key not in seen:                          # the same day called dry twice in one briefing counts once
                seen.add(key)
                out.append({**g, "quote": s})
    return out


# ----- what happened -------------------------------------------------------------------------------
def wx_reports(text: str) -> list[dict]:
    """[{t, wet, m}] from an IEM CSV with wxcodes and p01i"""
    out, coded = [], False
    for r in csv.DictReader(io.StringIO(text)):
        if r.get("valid"):
            codes = [w.lstrip("+-") for w in (r.get("wxcodes") or "").split() if not w.startswith("VC")]
            codes = [w for w in codes if w not in ("null", "M")]
            coded |= bool(codes)
            p = r.get("p01i")
            out.append({"t": datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc),
                        "wet": any(c in w for w in codes for c in WET_CODES),
                        "m": None if p in (None, "", "null", "M") else 0.0 if p == "T" else float(p) * 0.0254})
    if not coded:
        out = [{**r, "t": r["t"] - timedelta(minutes=30), "wet": r["m"] > 0, "hour": True} for r in out if r["m"] is not None]
    return sorted(out, key=lambda r: r["t"])


def spells(reports: list[dict]) -> list[dict]:
    """[{start, last, stop, n, m}]: runs of wet reports; `stop` is the first dry report after."""
    out: list[dict] = []
    gap = timedelta(hours=cfg()["join_h"])
    for i, r in enumerate(reports):
        if not r["wet"]:
            continue
        after = None if r.get("hour") else next((x["t"] for x in reports[i + 1:] if not x["wet"]), None)
        if out and r["t"] - out[-1]["last"] <= gap:
            out[-1].update(last=r["t"], stop=after or r["t"], n=out[-1]["n"] + 1, m=max(out[-1]["m"], r["m"] or 0.0))
        else:
            out.append({"start": r["t"], "last": r["t"], "stop": after or r["t"], "n": 1, "m": r["m"] or 0.0})
    return out


def enough(reports: list[dict], a: datetime, b: datetime) -> bool:
    hours = {r["t"].replace(minute=0) for r in reports if a <= r["t"] <= b}
    return len(hours) >= cfg()["min_hour_share"] * max(1.0, (b - a).total_seconds() / 3600)


def _hourly(reports: list[dict], a: datetime, b: datetime) -> float:
    """Water in the hourly totals; several reports in one hour carry a running total, so the hour's largest counts."""
    by: dict[datetime, float] = {}
    for r in reports:
        if a < r["t"] <= b + timedelta(minutes=5) and r["m"] is not None:
            k = r["t"].replace(minute=0)
            by[k] = max(by.get(k, 0.0), r["m"])
    return sum(by.values())


def check_dry(c: dict, reports: list[dict]) -> dict | None:
    if not enough(reports, c["from"], c["to"]):
        return None
    got = _hourly(reports, c["from"], c["to"])
    return {"right": got < cfg()["dry_m"], "happened_m": round(got, 6)}


def check_time(c: dict, reports: list[dict]) -> dict | None:
    k = cfg()
    lo, hi = c["from"] or c["to"], c["to"] or c["from"]
    near, slack = timedelta(hours=k["near_h"]), timedelta(hours=k["slack_h"])
    if not enough(reports, lo - near, hi + near):
        return None
    close = [s for s in spells(reports) if s["start"] <= hi + near and s["last"] >= lo - near]
    if not close:
        return {"right": False, "came": False}
    main = max(close, key=lambda s: (s["m"], s["n"]))       # the wettest one is the storm it meant
    if c["kind"] == "mostly":
        whole = _hourly(reports, main["start"] - timedelta(hours=1), main["stop"])
        part = _hourly(reports, max(lo, main["start"] - timedelta(hours=1)), min(hi, main["stop"])) if lo < main["stop"] else 0.0
        return {"right": part > whole / 2, "came": True, "start": _utc(main["start"]), "stop": _utc(main["stop"])} if whole > 0 else None
    at = main["start" if c["kind"] == "start" else "stop"]
    early = (c["from"] - at) if c["from"] and at < c["from"] else timedelta(0)
    late = (at - c["to"]) if c["to"] and at > c["to"] else timedelta(0)
    off = (late - early).total_seconds() / 3600
    return {"right": abs(off) * 3600 <= slack.total_seconds(), "came": True, "at": _utc(at), "off_h": round(off, 1)}


# ----- one pass ------------------------------------------------------------------------------------
def briefings(root: Path) -> list[dict]:
    """[{case, run, made, md, doc}]: every finished briefing, oldest first."""
    out = []
    for f in sorted((root / "cases").glob("*/runs/d*/briefing.md")):
        try:
            doc = json.loads((f.parents[2] / "question.json").read_text())
            made = datetime.strptime(f.parent.name[1:], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except (OSError, ValueError):
            continue
        if doc.get("events") and not doc.get("night_desk"):
            out.append({"case": f.parents[2].name, "run": f.parent.name, "made": made, "md": f.read_text(), "doc": doc,
                        "dir": f.parent})
    return sorted(out, key=lambda b: b["made"])


def claims(root: Path) -> list[dict]:
    """Every claim, with its briefing's place. A question asked again in the same words keeps both: each was read."""
    out = []
    for b in briefings(root):
        try:
            ev = events.parse(b["doc"]["events"][0])
        except events.EventError:
            continue
        tz = ZoneInfo(b["doc"]["events"][0]["window"].get("tz") or "America/New_York")
        for i, c in enumerate(find(b["md"], b["made"].astimezone(tz))):
            out.append({**c, "key": f"{b['case']}/{b['run']}/{i}", "case": b["case"], "run": b["run"], "made": b["made"],
                        "place": ev.place, "ev": b["doc"]["events"][0], "dir": b["dir"]})
    return out


def written(root: Path) -> list[dict]:
    out: dict[str, dict] = {}
    for f in sorted((root / cfg()["out_dir"]).glob("*/*/*.jsonl")):
        for ln in f.read_text().splitlines():
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            out[d["key"]] = d
    return list(out.values())


def summary(rows: list[dict]) -> dict:
    """{kind: {n, right}} over the sentences that could be checked, with the typical hours off for starts and stops."""
    out: dict[str, dict] = {}
    for r in rows:
        if r.get("right") is None:
            continue
        k = out.setdefault(r["kind"], {"n": 0, "right": 0})
        k["n"] += 1
        k["right"] += bool(r["right"])
        if r.get("off_h") is not None:
            k.setdefault("off", []).append(abs(r["off_h"]))
    for k in out.values():
        if "off" in k:
            off = sorted(k.pop("off"))
            k["typical_off_h"] = off[len(off) // 2]
    return out


def _next_number(c: dict, preds: dict[str, list[dict]], asks: list[dict]) -> dict | None:
    """The question's number in this briefing and in the next one that asked the same thing, unless half its hours were
    over by then: a number that has seen the snow fall hasn't moved, it knows."""
    from bb import scoretab
    try:                                                 # the sentence is about the question whose usual move it gives
        typical = {e["event"]: (e.get("confidence") or {}).get("shift_pts") for e in
                   json.loads((c["dir"] / "assembled.json").read_text())["events"]}
    except (OSError, ValueError, KeyError):
        typical = {}
    own = [a for a in asks if a["case"] == c["case"]]
    mine = next((a for a in own if typical.get(a["event"]) == c["points"]), own[0] if own else None)
    ps = [p for p in preds.get(mine["key"], []) if _t(p["made_utc"]) >= c["made"]] if mine else []
    if not ps:
        return None
    first = min(ps, key=lambda p: _t(p["made_utc"]))
    later = [p for a in asks if a["end"] == mine["end"] and scoretab.same_event(a, mine) for p in preds.get(a["key"], [])
             if _t(p["made_utc"]) > _t(first["made_utc"])]
    if not later:
        return None
    nxt = min(later, key=lambda p: _t(p["made_utc"]))
    opened = max(mine["start"], _t(first["made_utc"]))
    if _t(nxt["made_utc"]) - opened > (mine["end"] - opened) / 2:
        return None
    return {"was": float(first["p_raw"]), "next": float(nxt["p_raw"]), "next_utc": nxt["made_utc"]}


def _reports(sid: str, a: datetime, b: datetime, get) -> list[dict]:
    from urllib.parse import urlencode
    a, b = a.astimezone(timezone.utc) - timedelta(hours=1), b.astimezone(timezone.utc) + timedelta(hours=1)
    q = [("station", sid), ("data", "wxcodes"), ("data", "p01i"), ("year1", a.year), ("month1", a.month), ("day1", a.day), ("hour1", a.hour),
         ("year2", b.year), ("month2", b.month), ("day2", b.day), ("hour2", b.hour), ("tz", "Etc/UTC"), ("format", "onlycomma"),
         ("missing", "null"), ("trace", "T"), ("report_type", "3"), ("report_type", "4")]
    ask = net.insist if get is grib.http_get else get          # IEM: wait and ask again when it says "too often"
    return wx_reports(ask(config.load("outcomes")["iem_asos_url"] + "?" + urlencode(q), None).decode())


def _hours(c: dict) -> tuple[datetime, datetime]:
    """The hours whose reports settle a claim about time."""
    wide = timedelta(0) if c["kind"] == "dry" else timedelta(hours=cfg()["near_h"])
    return (c["from"] or c["to"]) - wide, (c["to"] or c["from"]) + wide


def _fetch(todo: list[dict], get) -> dict[str, tuple[str | None, list[dict]] | None]:
    """{claim key: (airport, its reports)}, one request an airport (IEM refuses a caller that asks often); None: no answer."""
    where, need, out = {}, {}, {}
    for c in todo:
        at = json.dumps(c["ev"].get("place"), sort_keys=True)
        if at not in where:
            where[at] = outcomes.station({**c["ev"], "variable": "precip_amount"}, "asos")[0]
        need.setdefault(where[at], []).append(c)
    for sid, cs in need.items():
        got: list[dict] | None = []
        if sid:
            try:
                got = _reports(sid, min(_hours(c)[0] for c in cs), max(_hours(c)[1] for c in cs), get)
            except (OSError, ValueError, KeyError) as e:
                print(f"bb.words: {sid}: {type(e).__name__}", file=sys.stderr)                # tried again tomorrow
                got = None
        for c in cs:
            a, b = _hours(c)
            out[c["key"]] = None if got is None else (sid, [r for r in got if a <= r["t"] <= b + timedelta(hours=1)])
    return out


def check(root: Path, now: datetime, get=grib.http_get) -> list[dict]:
    """The claims that can be settled now and aren't written yet, each as one line."""
    from bb import ledger, scoretab
    k, have, out = cfg(), {d["key"] for d in written(root)}, []
    todo = [c for c in claims(root) if c["key"] not in have]
    if not todo:
        return []
    preds: dict[str, list[dict]] = {}
    outs: dict[str, dict] = {}
    for ln in ledger.read(root / "ledger"):
        if ln.get("kind") == "prediction" and ln.get("issuer") == "desk_team" and ln.get("status") == "ok" and ln.get("p_raw") is not None:
            preds.setdefault(ln["event"], []).append(ln)
        elif ln.get("kind") == "outcome_event" and ln.get("status") == "verified":
            outs[ln["event"]] = ln
    asks = scoretab.asks(root)
    timed = [c for c in todo if c["kind"] not in ("move", "amount") and _hours(c)[1] + timedelta(hours=k["settle_h"]) <= now]
    reports = _fetch(timed, get)
    for c in todo:
        got, sid = None, None
        if c["kind"] == "move":
            n = _next_number(c, preds, asks)
            if n:
                from bb import render
                moved = abs(render.display_pct(n["next"]) - render.display_pct(n["was"]))
                got = {"right": None, "past": moved > c["points"], "points": c["points"], "moved_points": moved, **n}
        elif c["kind"] == "amount":
            o = next((outs[a["key"]] for a in asks if a["case"] == c["case"] and a["key"] in outs
                      and outs[a["key"]].get("event_kind") in ("snow_total", "precip_total")), None)
            if o:
                v = float(o["value"]) / 0.0254
                got = {"right": c["low_in"] <= round(v, 2) <= c["high_in"], "happened_m": o["value"]}
        else:
            if reports.get(c["key"]) is None:               # not over yet, or the archive didn't answer
                continue
            sid, rows = reports[c["key"]]
            got = (check_dry if c["kind"] == "dry" else check_time)(c, rows) if sid else None
            if got is None and now < _hours(c)[1] + timedelta(days=k["give_up_days"]):
                continue
            got = got or {"right": None, "why": "the airport didn't report enough hours" if sid else "no airport close enough"}
        if got:
            out.append({"schema": "words.v1", **{x: c[x] for x in ("key", "case", "run", "kind", "quote", "place")}, "station": sid,
                        **{x: _utc(c[x]) if isinstance(c[x], datetime) else c[x] for x in ("made", "from", "to", "low_in", "high_in", "points")
                           if c.get(x) is not None}, **got, "written_utc": _utc(now)})
    return out


def write(root: Path, now: datetime, run: str, get=grib.http_get) -> Path | None:
    lines = check(root, now, get)
    if not lines:
        return None
    p = root / cfg()["out_dir"] / f"{now:%Y}" / f"{now:%m}" / f"{run}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.writelines(json.dumps(ln, sort_keys=True) + "\n" for ln in lines)
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.words")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--run", required=True)
    sub.add_parser("claims")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        p = write(config.ROOT, datetime.now(timezone.utc), a.run)
        print(json.dumps({"ok": True, "path": str(p.relative_to(config.ROOT)) if p else None}))
    else:
        for x in claims(config.ROOT):
            print(json.dumps({k: str(v) for k, v in x.items()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
