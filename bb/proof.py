"""What the Scorecard says (step 4 P1 segment 9, JC-P1-7). Its first screen is `summary` (bb.judgments); the rest is a tap down.

Every sentence and every figure is made here, so the page only lays them out. Counts are given as counts ("2 of 3"), never as a
percentage, until there are enough to mean one; a comparison is made only on days both forecasters had.

    python -m bb.proof            (prints the card's payload)
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bb import config, dayscore, ledger, render, units, watchrate, words

LEADS = [("1", "A day ahead"), ("2-3", "2 to 3 days ahead"), ("4-7", "4 to 7 days ahead"), ("0", "The same morning")]
SEASONS = {12: "Winter", 1: "Winter", 2: "Winter", 3: "Spring", 4: "Spring", 5: "Spring", 6: "Summer", 7: "Summer", 8: "Summer",
           9: "Autumn", 10: "Autumn", 11: "Autumn"}
WORD_KINDS = {"start": "When it said rain or snow would start", "stop": "When it said rain or snow would stop",
              "dry": "Days it called dry", "mostly": "The hours it said most would fall", "amount": "How much it said would fall"}
TIMING = ("start", "stop", "mostly")
WEATHER = {"snow": "snow", "ice": "ice", "wind": "strong wind", "cold": "hard cold", "rain": "heavy rain", "storms": "severe storms"}
MISSES, QUOTES = 30, 30
FEW = 10                   # fewer scored questions than this say little about the next one


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _day(d: str | date) -> str:
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d:%a} {d.day} {d:%b}"


def _local(utc: str) -> datetime:
    return _t(utc).astimezone(ZoneInfo(config.load("dayscore")["tz"]))


def _clock(utc: str) -> str:
    t = _local(utc)
    return f"{t.strftime('%I').lstrip('0')}:{t:%M} {t.strftime('%p').lower()}"


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def season(day: str) -> tuple[str, str]:
    """"""
    d = date.fromisoformat(day)
    y = d.year - 1 if d.month < 3 else d.year
    name = SEASONS[d.month]
    return (f"{y}-{(d.month % 12) // 3}" if name != "Winter" else f"{y}-9", f"Winter {y}-{(y + 1) % 100:02d}" if name == "Winter" else f"{name} {y}")


def lean(c: dict) -> bool | None:
    """Which way the answer that counts leaned; None near even odds."""
    from bb import officialcall
    pct = c["team_pct"] if c["team_pct"] is not None else c["quick_pct"]
    return None if pct is None else officialcall.lean(pct / 100)


def questions(cases: list[dict]) -> dict:
    """Counts over scored cases: how many can be set beside the official forecast, and who was right."""
    got = {k: 0 for k in ("both_right", "we_won", "they_won", "both_wrong", "no_lean")}
    for c in cases:
        if c.get("against_official") in got:
            got[c["against_official"]] += 1
    n = sum(got.values())
    calls = [(lean(c), c["happened"]) for c in cases]
    called = n - got["no_lean"]
    return {"scored": len(cases), "leaned": sum(a is not None for a, _ in calls), "right": sum(a == b for a, b in calls),
            "compared": n, "called": called, "we_right": got["both_right"] + got["we_won"],
            "they_right": got["both_right"] + got["they_won"], **got}


def question_line(q: dict) -> str:
    if not q["scored"]:
        return "None of your questions has been scored yet."
    out, near = [], q["scored"] - q["leaned"]
    if q["leaned"]:
        out.append(f"Bluebird was right on {q['right']} of {q['leaned']}.")
    if near:
        out.append(f"On {near}{' more' if q['leaned'] else ''}, it sat too near even odds to count.")
    if q["called"]:
        out.append(f"An official forecast was saved for {q['called']} of them: it was right on {q['they_right']}, Bluebird on {q['we_right']}.")
    elif q["leaned"]:
        out.append("None has an official forecast saved to set beside it yet.")
    if q["scored"] < FEW:
        out.append("Too few to judge yet.")
    return " ".join(out)


# ----- the daily scoreboard ----------------------------------------------------------------------
def _off(k: float) -> str:
    return units.render_delta(k, 1, sign=False).replace(" ", "")


def board(rows: list[dict]) -> dict | None:
    """The scoreboard for one season: a table a lead, each forecaster's typical miss beside the Weather Service's on the
    same days, the days its range held, and rain and snow days called."""
    s, names = dayscore.summary(rows), dayscore.cfg()["names"]
    if not s["days"]:
        return None
    leads = []
    for key, label in LEADS:
        got = s["leads"].get(key) or {}
        temps = []
        for who, v in (got.get("temp") or {}).items():
            b = v.get("beside_nws")
            temps.append({"who": who, "name": names[who], "off_f": round(v["off_k"] * 1.8, 1), "off": _off(v["off_k"]), "n": v["n"],
                          "beside_f": round(b["nws_off_k"] * 1.8, 1) if b else None,
                          "closer": f"closer than the Weather Service on {b['closer']} of {b['n']}" if b else None,
                          "margin": None if not b or b.get("margin_k") is None else [round(x * 1.8, 1) for x in b["margin_k"]],
                          "range": f"range held {v['range_held']} of {v['range_n']}" if v.get("range_n") else None})
        wet = []
        for var in ("rain", "snow"):
            for who, v in (got.get(var) or {}).items():
                came = v["hit"] + v["miss"]
                wet.append({"what": var, "who": who, "name": names[who], "n": v["n"], "days": came, "caught": v["hit"],
                            "false_alarms": v["false_alarm"]})
        if temps or wet:
            leads.append({"id": key, "label": label, "temps": sorted(temps, key=lambda t: (t["off_f"], t["name"])), "wet": wet})
    n = len({r["date"] for r in rows})
    return {"days": n, "place_days": s["days"], "leads": leads,
            "line": f"{_n(n, 'day')} so far, {_day(s['first'])} to {_day(s['last'])}." if n > 1 else f"One day so far, {_day(s['first'])}.",
            "early": n < 28}


def board_line(b: dict | None) -> str:
    """"""
    lead = next((ld for ld in (b or {}).get("leads", []) if ld["id"] == "1"), None)
    by = {t["who"]: t for t in (lead or {}).get("temps", [])}
    if not by.get("nws"):
        return "The first days are still being checked."
    app = by.get("openmeteo")
    if app and app["beside_f"] is not None:
        out = f"A day ahead, Open-Meteo (a feed free weather apps use) missed by {app['off_f']:.1f}°F; the Weather Service by {app['beside_f']:.1f}°F."
    else:
        out = f"A day ahead, the Weather Service missed by {by['nws']['off_f']:.1f}°F."
    mine = by.get("shown")
    if mine and mine["beside_f"] is not None:
        return out + f" WeatherNext, which Bluebird shows you, missed by {mine['off_f']:.1f}°F; the Weather Service by {mine['beside_f']:.1f}°F on the same days."
    return out + " Bluebird's own aren't scored yet."


# ----- its words ---------------------------------------------------------------------------------
def found(r: dict) -> str:
    """What the record showed, for one checked sentence."""
    k = r["kind"]
    if k == "dry":
        return "It stayed dry." if r["right"] else f"{units.render(r['happened_m'], 'length', 2)} fell."
    if k == "amount":
        return f"It got {units.render(r['happened_m'], 'length', 1)}."
    if r.get("came") is False:
        return "It never came."
    if k in ("start", "stop") and r.get("at"):
        return f"It {'started' if k == 'start' else 'stopped'} {_day(_local(r['at']).date())} at {_clock(r['at'])}."
    if k == "mostly" and r.get("start"):
        return f"It fell from {_clock(r['start'])} to {_clock(r['stop'])}, {_day(_local(r['start']).date())}."
    return "It happened as said." if r["right"] else "It didn't happen as said."


def _spells(rows: list[dict]) -> int:
    """How many separate stretches of time the sentences are about: five briefings calling one Friday dry are one."""
    by: dict[str, list[tuple[str, str]]] = {}
    for r in rows:
        by.setdefault(r.get("place") or "", []).append((r["from"], r["to"]))
    n = 0
    for spans in by.values():
        end = ""
        for a, b in sorted(spans):
            n += a >= end
            end = max(end, b)
    return n


def _storms(rows: list[dict], gap_h: float = 12) -> int:
    """How many separate storms the timing sentences are about: nine calls on one Monday's snow are one storm."""
    by: dict[str, list[datetime]] = {}
    for r in rows:
        if r.get("from") or r.get("to"):
            by.setdefault(r.get("place") or "", []).append(_t(r.get("from") or r["to"]))
    return sum(1 + sum(b - a > timedelta(hours=gap_h) for a, b in zip(sorted(ts), sorted(ts)[1:])) for ts in by.values())


def words_line(rows: list[dict]) -> str:
    """Timing and dry days apart: many easy dry days would hide the hours it got wrong."""
    out = []
    for name, ks in (("When rain or snow would start, stop or fall", TIMING), ("How much would fall", ("amount",))):
        got = [r for r in rows if r["kind"] in ks]
        if got:
            n = _storms(got) if ks == TIMING and len(got) > 1 else 0
            out.append(f"{name}: right {sum(bool(r['right']) for r in got)} of {len(got)}" + ((", all about one storm." if n == 1 else f", over {n} storms.") if n else "."))
    dry = [r for r in rows if r["kind"] == "dry"]
    if dry:
        out.append(f"Dry days: right {sum(bool(r['right']) for r in dry)} of {len(dry)}, about {_n(_spells(dry), 'separate stretch', 'separate stretches')}.")
    return " ".join(out) or "No sentence has been checked yet."


def moves_line(rows: list[dict]) -> str | None:
    """"Often moves about N" is a usual move, so about 1 in 3 should go past it: shown, never marked right or wrong."""
    got = [r for r in rows if r["kind"] == "move" and r.get("past") is not None]
    if not got:
        return None
    return (f"It gave a usual move for the odds {_n(len(got), 'time')}. They moved further {sum(r['past'] for r in got)} of {len(got)}. "
            "About 1 in 3 is normal, so this isn't marked right or wrong.")


def words_part(rows: list[dict]) -> dict:
    moves = moves_line(rows)
    rows = sorted((r for r in rows if r.get("right") is not None), key=lambda r: r["made"], reverse=True)
    kinds = []
    for k, v in words.summary(rows).items():
        off = v.get("typical_off_h")
        kinds.append({"kind": k, "label": WORD_KINDS[k], "right": v["right"], "n": v["n"],
                      "off": None if off is None else f"typically {off:g} hours off"})
    order = list(WORD_KINDS)
    return {"checked": len(rows), "line": words_line(rows), "moves": moves, "kinds": sorted(kinds, key=lambda x: order.index(x["kind"])),
            "quotes": [{"quote": r["quote"], "right": bool(r["right"]), "found": found(r), "day": _day(_local(r["made"]).date()), "case": r["case"]}
                       for r in rows[:QUOTES]]}


# ----- the daily watch ---------------------------------------------------------------------------
def watch_part(root: Path) -> dict:
    v = watchrate.live(root)
    if not v["heads_ups"]:
        line = "No Heads-up has gone out yet."
    elif not v["over"]:
        line = f"{_n(v['heads_ups'], 'Heads-up', 'Heads-ups')} sent. None can be checked yet."
    else:
        line = f"{_n(v['false_alarms'], 'false alarm')} in {_n(v['over'], 'Heads-up', 'Heads-ups')} checked."
        if v["open"]:
            line += f" {v['open']} more still to check."
    days = v["days_with_weather"]
    caught = (f"Rough weather came {_n(days, 'time')} where it was watching. It had a card up by the day before for {v['caught']}"
              + (f", and only that morning for {v['same_morning']}." if v["same_morning"] else ".") if days
              else f"No rough weather came where it was watching, on the {_n(v['dates_checked'], 'day')} checked so far." if v["days_checked"] else "")
    return {"line": line, "caught": caught, "heads_ups": [
        {"day": _day(_local(u["sent_utc"]).date()), "what": WEATHER.get(u["group"], str(u["group"])), "place": u["name"],
         "state": "Still to check" if u["state"] == "open" else "No station reported it" if u["came"] is None else "It came" if u["came"] else "False alarm",
         "came": u["came"]} for u in reversed(v["list"])][:10],
        "missed": [{"day": _day(m["day"]), "what": WEATHER[m["group"]], "place": m["name"]} for m in v["missed"][-10:]],
        "winters": [{"name": w["name"], "line": f"{w['false_alarms']} of {w['heads_ups']} Heads-ups would have been false alarms. It would have "
                     f"warned of {w['caught']} of {w['days_with_weather']} rough days."} for w in watchrate.archive(root)]}


# ----- trips -------------------------------------------------------------------------------------
def trips(root: Path, most: int | None = 8) -> list[dict]:
    out = []
    for f in sorted((root / config.load("receipts")["out_dir"]).glob("*.json")):
        try:
            r = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if r.get("ended_utc"):
            out.append({"plan": r["plan_id"], "title": r["title"], "ended_utc": r["ended_utc"], "complete": bool(r.get("complete")),
                        "rows": [{k: x.get(k) for k in ("what", "pct", "one_day", "happened", "measured", "official", "against_official")} for x in r.get("rows", [])]})
    return sorted(out, key=lambda r: r["ended_utc"], reverse=True)[:most]


# ----- misses ------------------------------------------------------------------------------------
def wrong_order(m: dict, now: datetime) -> tuple:
    """A wrong call from the last month outranks a wrong sentence; within each, the newest is first."""
    recent = m["kind"] == "call" and date.fromisoformat(m["date"]) >= (now - timedelta(days=30)).date()
    return (recent, m["date"])


def trip_misses(root: Path) -> list[dict]:
    """Wrong rows of finished receipts."""
    from bb import officialcall
    c, out = config.load("receipts"), []
    by_hand = {r["plan"] for r in c.get("receipts") or []}
    for t in trips(root, None):
        for r in t["rows"] if t["complete"] and t["plan"] not in by_hand else []:
            way = officialcall.lean(r["pct"] / 100)
            if r["happened"] is None or way is None or way == r["happened"]:
                continue
            off = r.get("official")
            out.append({"kind": "call", "date": _local(t["ended_utc"]).date().isoformat(),
                        "said": f"Said {r['pct']}%{' on the likeliest day' if r.get('one_day') else ''}: {r['what']}, {t['title'].removeprefix('How ').removesuffix(' turned out')} trip.",
                        "happened": f"It got {r['measured']}.", "official": _official(off), "case": None})
    return out


def kville_misses(root: Path) -> list[dict]:
    """Nights the evening number leaned the wrong way on grace."""
    from bb import officialcall, scoring
    out = []
    for r in scoring.kville_items(ledger.read(root / "ledger")):
        way, came = officialcall.lean(r["p"]), r["y"] >= 0.5
        if r["issuer"] == "bb_baseline" and r["checkpoint"] == "evening" and way is not None and way != came:
            out.append({"kind": "call", "date": r["date"], "said": f"Said {render.display_pct(r['p'])}%: grace in K-ville at the start of your shift.",
                        "happened": "Grace came." if came else "No grace.", "official": None, "case": None})
    return out


def _official(off: dict | None) -> str | None:
    if not off or off.get("right") is None:
        return None
    return f"The official forecast ({off['words']}) was {'right' if off['right'] else 'wrong too'}."


def misses(cases: list[dict], w: list[dict], watch: dict, now: datetime, more: list[dict] = ()) -> list[dict]:
    """What it got wrong, one line each, whatever kind: wrong calls of the last month first, then the newest."""
    out = list(more)
    for c in cases:
        pct = c["team_pct"] if c["team_pct"] is not None else c["quick_pct"]
        way = None if c.get("quick_basis") == "history" else lean(c)
        if way is None or way == c["happened"]:
            continue
        out.append({"kind": "call", "date": c["date"], "said": f"Said {pct}%: {c['question']}", "happened": "It happened." if c["happened"] else "It didn't happen.",
                    "official": _official(c.get("official")), "case": c["case"]})
    said: dict[tuple, dict] = {}                         # one sentence is one miss, however many things in it were wrong
    for r in w:
        if r.get("right") is False:
            m = said.setdefault((r["case"], r["quote"]), {"kind": "words", "date": _local(r["made"]).date().isoformat(),
                                                          "said": "“" + r["quote"] + "”", "happened": found(r), "official": None, "case": r["case"]})
            if found(r) not in m["happened"]:
                m["happened"] += " " + found(r)
    out += said.values()
    for u in watch["list"]:
        if u["came"] is False:
            out.append({"kind": "call", "date": _local(u["sent_utc"]).date().isoformat(), "said": f"A Heads-up for {WEATHER.get(u['group'], u['group'])}, {u['name']}.",
                        "happened": "A false alarm.", "official": None, "case": None})
    for m in watch["missed"]:
        out.append({"kind": "call", "date": m["day"], "said": f"No warning of {WEATHER[m['group']]}, {m['name']}.", "happened": "It came anyway.", "official": None, "case": None})
    out.sort(key=lambda m: wrong_order(m, now), reverse=True)
    return [{**m, "day": _day(m["date"])} for m in out]


# ----- the card ----------------------------------------------------------------------------------
def payload(root: Path, now: datetime) -> dict:
    from bb import judgments, scoretab, stormscore
    cases = scoretab.record(root, now)["cases"]
    mine = [c for c in cases if not c["auto"] and c.get("quick_basis") != "history"]
    days, said = dayscore.scored(root), words.written(root)
    wt, wlive = watch_part(root), watchrate.live(root)
    wp, q = words_part(said), questions(mine)
    wrong = misses(cases, said, wlive, now, trip_misses(root) + kville_misses(root))
    v = ledger.votes(ledger.read(root / "ledger"))
    keys: dict[str, str] = {}
    for d in [r["date"] for r in days] + [c["date"] for c in mine]:
        k, name = season(d)
        keys[k] = name
    seasons = []
    for k in sorted(keys, reverse=True):
        qs = questions([c for c in mine if season(c["date"])[0] == k])
        seasons.append({"id": k, "label": keys[k], "questions": question_line(qs), "board": board([r for r in days if season(r["date"])[0] == k])})
    now_b = seasons[0]["board"] if seasons else None
    try:
        first = judgments.summary(root, now, cases, mine, q, said, wlive)
    except Exception as e:  # noqa: BLE001 - the page then shows the older first screen; the rest of the card still goes
        print(f"judgments failed: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        first = None
    try:
        storms = stormscore.payload(root, now)
    except Exception as e:  # noqa: BLE001 - as above
        print(f"storms failed: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)
        storms = None
    return {"summary": first, "storms": storms, "tiles": [
        {"id": "questions", "label": "Your questions", "line": question_line(q)},
        {"id": "days", "label": "Highs and lows", "line": board_line(now_b), "early": bool(now_b and now_b["early"])},
        {"id": "words", "label": "Its words", "line": wp["line"]},
        {"id": "watch", "label": "Heads-ups", "line": wt["line"]}],
        "misses": wrong[:MISSES], "miss_count": len(wrong), "seasons": seasons, "words": wp, "watch": wt, "trips": trips(root),
        "votes": f"You marked {sum(v.values())} of {_n(len(v), 'briefing')} useful." if v else None,
        "note": "Bluebird counts as having said yes at 60% or more and no at 40% or less. Rain chances of 50% or more count as the official forecast saying yes."}


def card(now: datetime, root: Path, version: str | None = None, writer: str = "proof") -> dict:
    from bb import scoretab
    return scoretab._card("scorecard/proof/latest", payload(root, now), now, version, writer)


def main() -> int:
    print(json.dumps(payload(config.ROOT, datetime.now(timezone.utc)), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
