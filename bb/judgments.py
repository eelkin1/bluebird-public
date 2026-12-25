"""`summary(...)` goes into `scorecard/proof/latest`. It scores nothing: it reads what bb.proof, bb.watchrate, bb.modelrecord and
bb.recordcard already counted and says it once. Rules: a verdict is "so far" until there is enough behind it
(config/deskroom.yaml `scorecard.judge`); Bluebird is called better or worse than the computers only when bb.recordcard's own rule
says so; no forecaster is judged before the count in ops/prereg/forecaster-records.md.
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

from bb import config, modelrecord, units

TIMING = ("start", "stop", "mostly")
SAY = {"questions": "what will happen", "timing": "when it starts and stops"}
HOW = {"green": "Good", "amber": "Mixed", "red": "Weak"}


HOME_TOWNS = Path("reports/scorecard/home_towns.json")

def _cfg() -> dict:
    return config.load("deskroom")["scorecard"]


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def _f(k: float) -> float:
    return round(k * 1.8, 1)


def _off(k: float) -> str:
    return units.render_delta(k, 1, sign=False).replace(" ", "")


def grade(right: int, n: int) -> str:
    """green, amber or red for a share; grey with nothing to share."""
    j = _cfg()["judge"]
    return "none" if not n else "green" if right / n >= j["good"] else "red" if right / n < j["poor"] else "amber"


def mark(case: dict) -> str:
    """right, wrong, even (too near even odds to say) or skipped (answered from past years only)."""
    from bb import proof
    if case.get("quick_basis") == "history":
        return "skipped"
    way = proof.lean(case)
    return "even" if way is None else "right" if way == case["happened"] else "wrong"


def _j(id_: str, label: str, verdict: str, tone: str, num: str | None, unit: str | None, evidence: str, short: str | None = None, **kw) -> dict:
    """`short` is the same verdict in the few words the first screen has room for."""
    return {"id": id_, "label": label, "verdict": verdict, "short": short or verdict, "tone": tone, "num": num, "unit": unit, "evidence": evidence, **kw}


# ----- the judgments ------------------------------------------------------------------------------------
def expected(mine: list[dict]) -> tuple[float, float]:
    """How many of the counted answers its own odds said it would get right, and how much luck moves that (one standard deviation).
    Sure things should nearly all come true; 70% answers should come true seven times in ten."""
    ps = [(c["team_pct"] if c["team_pct"] is not None else c["quick_pct"]) / 100 for c in mine if mark(c) in ("right", "wrong")]
    return sum(max(p, 1 - p) for p in ps), math.sqrt(sum(p * (1 - p) for p in ps))


def questions(q: dict, mine: list[dict]) -> dict:
    """"""
    from bb import proof
    j, counted = _cfg()["judge"], [c for c in mine if mark(c) in ("right", "wrong")]
    n, right = len(counted), sum(mark(c) == "right" for c in counted)
    if not n:
        return _j("questions", "Your questions", "None scored yet", "none", None, None, "Each one is scored once its time is up.")
    want, luck = expected(mine)
    few, short_by = n < j["questions_min"], (want - right) / max(luck, 0.5)
    ok = short_by <= j["short_ok"]
    verdict, tone = (f"Right on {right} of {n} so far", "none") if few else ("As right as it said it would be", "green") if ok else (
        ("Surer than it should be", "red") if short_by > j["short_poor"] else ("A little too sure of itself", "amber"))
    wrong = sorted((c["date"] for c in counted if mark(c) == "wrong"), reverse=True)
    ev = f"Its own odds expected about {round(want)}. " + ("No misses yet." if not wrong else f"One miss, {proof._day(wrong[0])}." if len(wrong) == 1 else f"{len(wrong)} misses, the last on {proof._day(wrong[0])}.")
    return _j("questions", "Your questions", verdict, tone, f"{right} of {n}", "right", ev, ("About as expected so far" if ok else "Below its own odds so far") if few else None, few=few, marks=[mark(c) for c in mine if mark(c) != "skipped"][::-1])


def calls(cases: list[dict], q: dict, chief: dict | None) -> dict:
    """The final number beside the computers' starting number, and beside the official forecast."""
    from bb import recordcard
    got = [str(c["verdict"]) for c in cases if c.get("verdict")]
    closer, further, same = (sum(v.startswith(w) for v in got) for w in ("closer", "further", "same"))
    if not got:
        return _j("calls", "Final calls", "None scored yet", "none", None, None, "Each one is set beside what the computer models said on their own.", closer=0, same=0, further=0)
    enough = recordcard._enough(chief)
    m = chief["margin"] if enough else None
    verdict, tone = ("Better than the computers", "green") if m and m[0] > 0 else ("Worse than the computers", "red") if m and m[1] < 0 else (
        "No clear edge over the computers" + ("" if enough else " yet"), "amber")
    short = {"green": "Better", "red": "Worse"}.get(tone, "No clear edge" + ("" if enough else " yet"))
    num, unit = f"{closer} of {len(got)}", "closer than the computers"
    if not enough and same * 2 > len(got):          # nothing to be better or worse at: it kept their number
        verdict, tone, short = "It has hardly changed the computers' numbers so far", "none", "Hardly changes the numbers"
        num, unit = f"{same} of {len(got)}", "close to the computers"
    ev = f"A change under {config.load('deskroom')['scorecard']['same_pct']} points counts as the same. " if same else ""
    ev += (f"Beside the official forecast, on {_n(q['called'], 'question')}: it was right on {q['they_right']}, Bluebird on {q['we_right']}." if q["called"]
          else "No official forecast was saved beside one yet.")
    return _j("calls", "Final calls", verdict, tone, num, unit, ev, short, few=not enough, closer=closer, same=same, further=further)


def timing(said: list[dict]) -> dict:
    from bb import proof
    got = [r for r in said if r["kind"] in TIMING and r.get("right") is not None]
    if not got:
        return _j("timing", "Timing", "None checked yet", "none", None, None, "When rain or snow starts and stops, checked against the airports.")
    right, storms = sum(bool(r["right"]) for r in got), proof._storms(got)
    tone, few = grade(right, len(got)), storms < _cfg()["judge"]["storms_min"]
    word = HOW[tone]
    verdict = f"{word} on start and stop times" + (f" in {'its one storm' if storms == 1 else _n(storms, 'storm')} so far" if few else "")
    short = verdict.replace(" on start and stop times", "")
    ev = "Too few storms to judge." if few else f"From {storms} storms."
    dry = [r for r in said if r["kind"] == "dry" and r.get("right") is not None]
    if dry:
        ev += f" Dry days: right {sum(bool(r['right']) for r in dry)} of {len(dry)}."
    return _j("timing", "Timing", verdict, "none" if few else tone, f"{right} of {len(got)}", "right", ev, short, few=few, storms=storms)


def warnings(live: dict, winters: list[dict]) -> dict:
    j, over, false, days, caught = _cfg()["judge"], live["over"], live["false_alarms"], live["days_with_weather"], live["caught"] + live["same_morning"]
    missed, few = days - caught, over < j["heads_ups_min"]
    ev = ""
    if winters:
        d, c, f, h = (sum(w[k] for w in winters) for k in ("days_with_weather", "caught", "false_alarms", "heads_ups"))
        ev = f"Replayed on past winters: warned of {c} of {d} rough days, and {f} of {h} warnings were false."
    if not over:
        return _j("warnings", "Warnings", f"{_n(missed, 'rough day')} missed" if missed else "None checked yet", "red" if missed else "none", None, None, ev or "None can be checked yet.", few=True)
    share = false / over
    if missed:
        verdict, tone = f"Missed {_n(missed, 'rough day')}", "red" if missed * 2 >= days else "amber"
    elif few:
        verdict, tone = ("No false alarms or misses so far", "green") if not false else (f"{_n(false, 'false alarm')} so far", "amber")
    else:
        verdict, tone = ("Few false alarms", "green") if share <= j["false_good"] else ("Too many false alarms", "red") if share > j["false_poor"] else ("Some false alarms", "amber")
    return _j("warnings", "Warnings", verdict, "none" if few and not missed else tone, f"{over - false} of {over}", "came true", ev, "No misses so far" if tone == "green" and few else None, few=few)


def _models_line(m: dict | None) -> tuple[str, str, str, str] | None:
    """(verdict, number, its unit, evidence): which model to trust on storm tracks, from past storms and live ones."""
    t = m and m["tracks"].get(str(m["judge_day"]))
    if not t or not t["closer"]:
        return None
    a, b = t["closer"], "gfs" if t["closer"] == "ecmwf" else "ecmwf"
    who, mi = {"ecmwf": "European", "gfs": "American"}, lambda k: round(k / 1.609344 / 5) * 5
    return (f"The {who[a]} model beats the {who[b]} on storm tracks", str(mi(t["km"][a])), "miles off", f"{m['judge_day']} days ahead, over {t['storms']} storms. The {who[b]} model: {mi(t['km'][b])} miles.")


def storms(got: dict) -> dict | None:
    """Which way each storm went, beside a blind pick (ops/prereg/storm-score.md); None until a storm has been on the page."""
    from bb import stormscore
    c, wait = got["code"], got["waiting"]
    if not c["of"] and not wait and not got.get("models"):
        return None
    line = _models_line(got.get("models"))
    team = [f"the {t['name']} got {t['right']} of {t['of']}" + (f" ({b['verdict'][0].lower()}{b['verdict'][1:]})" if (b := t.get("beside") or {}).get("verdict") else "") for t in got["team"] if t["of"]]
    if not c["of"] and line:
        return _j("storms", "Storm tracks", line[0], "blue", line[1], line[2], line[3], few=True)
    if not c["of"]:
        soon = wait[0]
        return _j("storms", "Storm tracks", "None scored yet", "none", None, None, f"{soon['day'].split(',')[0]}'s storm is {'being checked' if soon['over'] else 'the first to be checked, once it has passed'}.", few=True)
    words, tone = stormscore.verdict(c)
    ev = f"A blind pick would get about {c['blind']:g}." + (f" {' and '.join(team)}.".replace(" the", " The", 1) if team else "")
    return _j("storms", "Storm tracks", words, tone, f"{c['right']} of {c['of']}", "right way", ev, few=tone == "none") if not line or tone != "none" else _j("storms", "Storm tracks", line[0], "blue", line[1], line[2], line[3] + f" The way each storm went: {c['right']} of {c['of']} called right.", few=True)


def near(lat: float | None, lon: float | None) -> str:
    """"""
    from bb import anyplace
    places, reg = _cfg()["rivals"]["places"], config.load("places")["places"]
    if lat is None or lon is None:
        return next(iter(places))
    return min(places, key=lambda st: anyplace.km(lat, lon, float(reg[st.lower()]["lat"]), float(reg[st.lower()]["lon"])))


def _names(ns: list[str]) -> str:
    return ns[0] if len(ns) == 1 else ", ".join(ns[:-1]) + " and " + ns[-1]


def _leans(x: dict, limit: float, sides: tuple[str, ...]) -> str:
    """"Reads highs about 4°F too cold." for each side that is steadily off one way."""
    out = [f"Reads {k} about {abs(_f(x[k]['lean_k'])):.0f}°F too {'warm' if x[k]['lean_k'] > 0 else 'cold'}" + (", which is most of its miss." if abs(x[k]["lean_k"]) >= _cfg()["rivals"]["mostly_lean"] * x[k]["off_k"] else ".")
           for k in sides if k in x and abs(x[k]["lean_k"]) >= limit]
    return " ".join(out) or "No steady lean warm or cold."


# ----- against humans and computers ---------------------------------------------------------------
def _beats(x: dict, names: dict[str, str]) -> str:
    """Who Bluebird was clearly closer than, and who it can't be told from."""
    ahead, behind = ([m["id"] for m in x["who"] if m["id"] != "bb" and (g := x["gaps"][m["id"]]) and (g[1] < 0 if way < 0 else g[0] > 0)] for way in (-1, 1))
    level = [m["id"] for m in x["who"] if m["id"] != "bb" and m["id"] not in ahead + behind]
    the = lambda ids: _names([names[i] for i in ids])     # noqa: E731
    if not level and not behind:
        return "Bluebird was clearly closer than all of them."
    bits = ([f"clearly closer than {the(ahead)}"] if ahead else []) + ([f"about even with {the(level)}"] if level else []) + ([f"clearly further off than {the(behind)}"] if behind else [])
    return f"Bluebird was {_names(bits)}."


def rivals(root: Path, here: dict, mine: list[dict]) -> dict | None:
    """Bluebird, human forecasters and the models"""
    c = _cfg()["rivals"]
    try:
        rec = json.loads((root / modelrecord.OUT).read_text())
    except (OSError, ValueError):
        return None
    names, cells = {k: v["say"] for k, v in c["who"].items()}, {}
    for p, seasons in rec["places"].items():
        for s, x in seasons.items():
            part = [k for k in c["seasons"] if k in x["seasons"]]
            when = f"{c['months'][part[0]][0]} to {c['months'][part[-1]][1]}" if s == "all" and len(part) < 4 else None
            rows = [{"id": m["id"], "name": c["who"][m["id"]]["name"], "by": c["who"][m["id"]]["by"], "off_f": _f(m["off_k"]), "off": _off(m["off_k"]),
                     **{k: _off(m[k]["off_k"]) for k in ("highs", "lows") if k in m}, "lean": _leans(m, c["lean_k"], ("highs", "lows"))} for m in x["who"]]
            what = f"{_names([k for k in ('highs', 'lows') if k in x['kinds']]).capitalize()}{f', {when}' if when else ''}, {x['forecasts']:,} forecasts."
            line = _beats(x, names) if "gaps" in x else f"Bluebird has no mix of its own here in {c['seasons'].get(s, 'this season')} yet. {c['who'][x['who'][0]['id']]['name']} came closest."
            cells.setdefault(p, {})[s] = {"line": line, "what": what, "who": rows}
            if "without" in x:
                g = x["without"]["gap_nws"]
                cells[p][s]["without"] = (f"Without WeatherNext in the mix Bluebird would be {_off(x['without']['off_k'])} off, "
                                          + ("still clearly closer than" if g and g[1] < 0 else "clearly further off than" if g and g[0] > 0 else "about even with") + f" {names['nws']}.")
    years = _names([str(y) for y in rec["years"]])
    towns = near_towns(root, here)
    return {"place": near(here.get("lat"), here.get("lon")), "towns": towns, "places": [{"id": k, "name": v} for k, v in c["places"].items() if k in cells],
            "seasons": [{"id": "all", "name": "All year"}] + [{"id": k, "name": v.title()} for k, v in c["seasons"].items()], "cells": cells, "asked": asked(mine), "how":
            f"Every high and low in {years}, one and two days ahead, everyone on the same days and with what was out by 3 pm. The human forecasters are the Weather Service's local office, whose forecasts are all on file. "
            "They and the National Blend are graded on the hours they forecast for, the rest on the calendar day. Bluebird is its own mix of the models, the one behind its odds; each year was forecast with a mix learned only from the other year.",
            "caution": " ".join(x for x in (
                "This is a replay at the airport, not what you were shown: in the US, the highs and lows on your cards are the Weather Service's own forecast for your town.", towns and towns["line"],
                "Google also made WeatherNext's forecasts for those years again afterwards, which may flatter it and the mix.") if x)}


def near_towns(root: Path, here: dict) -> dict | None:
    """Bluebird's own town number beside the Weather Service's, in the towns near home that were tested (data/town/ws_compare.py); None anywhere else."""
    from bb import anyplace
    try:
        r = json.loads((root / HOME_TOWNS).read_text())
    except (OSError, ValueError):
        return None
    h, x = r["home"], r["near_home"]["both"]
    if here.get("lat") is None or here.get("lon") is None or anyplace.km(here["lat"], here["lon"], h["lat"], h["lon"]) > h["km"]:
        return None
    (_, lo, hi), off = x["closer_f"]["bb"], x["off_f"]
    way = "closer" if lo > 0 else "further" if hi < 0 else "even"
    how = {"closer": "clearly closer than", "further": "clearly further off than", "even": "about even with"}[way]
    ours, theirs = (f"{off[k]:.1f}°F" for k in ("bb", "ws"))
    return {"way": way, "short": f"In {h['towns']} towns near you, Bluebird was {how} them.",
            "line": f"In a two-year test in {h['towns']} towns near you, Bluebird's own number for a town was {how} theirs for the next three days, "
                    + (f"each typically {ours} off." if ours == theirs else f"typically {ours} off against {theirs}.")}


def asked(mine: list[dict]) -> list[dict]:
    """"""
    from bb import officialcall
    c, got = _cfg()["rivals"]["who"], [x for x in mine if mark(x) in ("right", "wrong") and x.get("official") and x.get("baseline_pct") is not None]
    if not got:
        return []
    said = {"bb": [mark(x) == "right" for x in got], "nws": [x["official"]["right"] for x in got], "computers": [officialcall.lean(x["baseline_pct"] / 100) == x["happened"] for x in got]}
    return [{"id": k, "name": c[k]["name"], "right": sum(v), "n": len(v)} for k, v in said.items()]


def rivals_row(m: dict | None) -> dict | None:
    """"""
    x = m and m["cells"].get(m["place"], {}).get("all")
    if not x or not any(r["id"] == "bb" for r in x["who"]):
        return None
    by = {r["id"]: r for r in x["who"]}
    model = next(r for r in x["who"] if r["id"] not in ("bb", "nws"))
    clear = x["line"].startswith("Bluebird was clearly closer than all")
    place = next(p["name"] for p in m["places"] if p["id"] == m["place"])
    towns = m.get("towns")
    split = clear and towns and towns["way"] != "closer"
    ev = f"Highs and lows at {place}'s airport over two past years, replayed. Human forecasters were {by['nws']['off']} off, the best model {model['off']}." + (f" {towns['short']}" if towns else "")
    level = "about even with the human forecasters" if towns and towns["way"] == "even" else "further off than the human forecasters"
    verdict = "Ahead at the airport in testing, not in towns" if split else "Closer than both in testing, not proven live yet" if clear else x["line"].rstrip(".")
    return _j("rivals", "Humans and computers", verdict, "blue", by["bb"]["off"], "typical miss at the airport", ev,
              "Ahead at the airport, not in towns" if split else "Ahead of both in testing" if clear else "Mixed in testing",
              said=None if not clear else f"In two-year tests of highs and lows it was {level} in towns near you, and closer than them at {place}'s airport." if split else
              f"In a two-year test at {place}'s airport, its own mix of models beat human forecasters and every single model on temperature.")


# ----- which model to trust -----------------------------------------------------------------------
def _span(day: str) -> str:
    d = datetime.fromisoformat(day)
    return f"{d:%B} {d.year}"


def _trust_cell(x: dict, c: dict, place: str) -> dict:
    """One place and span as the page shows it: who is closest on temperature, who on rain, then every model."""
    ms, few = c["models"], x["days"] < c["days_few"]
    say = lambda ids: _names([ms[i]["say"] for i in ids])     # noqa: E731
    cap = lambda t: t[0].upper() + t[1:]     # noqa: E731
    a = x["models"][0]
    first = cap(ms[a["id"]]["say"])
    others = [m["id"] for m in x["models"][1:] if m["id"] in x["close"]]
    if few:
        line = f"{first} has been closest, but {_n(x['days'], 'day')} {'is' if x['days'] == 1 else 'are'} too few to trust."
    elif not others:
        line = f"{first} is clearly the closest."
    elif len(others) < len(x["models"]) - 1 and len(others) <= 2:
        line = f"{first} is closest, about even with {say(others)}."
    else:
        line = f"{first} is closest, but not clearly: {len(others)} others are about even."
    if place == "every" and ms[a["id"]].get("us") and not few:
        line = line[:-1] + ", in the United States only."
    rain = None
    if x["rain"] and not few:           # a few days say nothing about rain: most models are right on all of them
        best = next(m for m in x["models"] if m["id"] == x["rain"][0])
        rain = f"On rain or no rain, {ms[best['id']]['say']} was right most often: {round(100 * best['rain'])}% of the time" + ("." if len(x["rain"]) > 1 else ", clearly the best.")
        if len(x["rain"]) > 1:
            rain = rain[:-1] + f", about even with {say(x['rain'][1:])}." if len(x["rain"]) <= 3 else rain[:-1] + f", with {len(x['rain']) - 1} others about even."
    top = max(m["off_k"] for m in x["models"])
    row = lambda m: {"id": m["id"], "name": ms[m["id"]]["name"], "by": ms[m["id"]]["by"], "off": _off(m["off_k"]), "share": min(1, round(m["off_k"] / top, 3)), "even": m["id"] in x["close"], "since": "United States only" if m["short"] and ms[m["id"]].get("us") else f"since {_span(m['since'])}" if m["short"] and _span(m["since"]) != _span(x["from"]) else None,
             "rain_pct": round(100 * m["rain"]) if "rain" in m else None,
             "lean": "No steady lean warm or cold." if abs(m["lean_k"]) < c["lean_k"] else f"Reads about {_off(abs(m['lean_k']))} too {'warm' if m['lean_k'] > 0 else 'cold'} on average.",
             "rain": f"Of {2 * m['rain_days']:,} forecasts it missed rain or snow {_n(m['missed'], 'time')} and called for it {_n(m['false'], 'time')} when none came." if "rain" in m else None}     # noqa: E731
    apart = [f"{cap(ms[m['id']]['say'])} {'covers only the United States' if ms[m['id']].get('us') else 'has a shorter record'}: {_off(m['off_k'])} off on {_n(m['days'], 'day')}." for m in x["apart"]]
    return {"line": line, "rain_line": rain, "days": x["days"], "since": _span(x["from"]), "few": few, "models": [row(m) for m in x["models"]], "apart": apart, "unused": [row(m) for m in x["unused"]]}


def trust(root: Path) -> dict | None:
    """Every place and both spans (bb.placemodels)"""
    from bb import placemodels
    try:
        t = placemodels.table(root)
    except (OSError, ValueError, KeyError):
        return None
    if not t or "every" not in t["all"]:
        return None
    c, names = config.load("placemodels"), {p["id"]: p["name"] for p in t["places"]}
    cells = {span: {p: _trust_cell(x, c, p) for p, x in t[span].items()} for span in ("mine", "all")}
    best = {span: [{"id": p, "place": names[p], "name": c["models"][x["models"][0]["id"]]["name"], "off": _off(x["models"][0]["off_k"]),
                    "note": f"{_n(x['days'], 'day')}, too few to trust" if x["days"] < c["days_few"] else "" if len(x["close"]) == 1 else "Not by a clear margin"} for p in names if (x := t[span].get(p))] for span in ("mine", "all")}
    out = [m["name"] for m in c["models"].values() if not m.get("used", True)]
    return {"unused": "Bluebird's forecasts don't use these. They're scored here only to see whether one is worth adding." if out else None,
            "spans": [{"id": "mine", "name": "Your days"}, {"id": "all", "name": "All time"}], "places": [{"id": "every", "name": "Everywhere"}] + [{"id": k, "name": v} for k, v in names.items()],
            "stays": [{"id": p["id"], "name": p["name"], "days": p["days"]} for p in t["places"]], "best": best, "cells": cells,
            "how": f"Each model's own forecast as it stood one and two days before, against an airport close to each place. Temperature is checked four times a day, about 1 and 7 am and pm, "
            f"the only hours every model gives. A day counts as wet with a hundredth of an inch or more. “Your days” follows you: each day since {_span(t['mine']['every']['from']) if 'every' in t['mine'] else 'you began'} is scored where you were. "
            "“All time” is every day on record at your places, back to early 2024. Each weather service's model is its best one for the place. "
            "A model that started later is put on the same scale by the days it shares with the others. The list ranks only the weather services Bluebird's forecasts use."}


def trust_row(m: dict | None) -> dict | None:
    """"""
    if not m:
        return None
    mine, all_ = m["cells"]["mine"].get("every"), m["cells"]["all"]["every"]
    x = mine or all_
    a, b = x["models"][0], all_["models"][0]
    if not mine or mine["few"]:
        verdict = f"{b['name']} over all time" if mine else f"{b['name']} is the closest"
    elif a["id"] == b["id"]:
        verdict = f"{a['name']}, on your days and over all time"
    else:
        verdict = f"{a['name']} on your days, {b['name']} over all time"
    us = "US places" if config.load("placemodels")["models"][b["id"]].get("us") else "places"
    ev = (f"Temperature over your {_n(x['days'], 'day')}, wherever you were. " if mine else "") + f"Over all time at your {us}, {b['name'] if b['name'] == 'WeatherNext' else 'the ' + b['name']} was {b['off']} off."
    close = [sum(m["even"] for m in cell["models"]) > 1 for cell in ((mine, all_) if mine else (all_,))]
    ev += " Neither lead is clear yet." if len(close) > 1 and all(close) else " That lead isn't clear yet." if close[-1] else " The lead on your days isn't clear yet." if close[0] else ""
    return _j("models", "Which model to trust", verdict, "blue", a["off"], "typical miss", ev, a["name"] if a["id"] == b["id"] else f"{a['name']} lately, {b['name']} over time")


def team(standing: dict | None, rec: dict | None, seats: list[dict], call: dict) -> list[dict]:
    """One line a member on what it has done so far, and how far along its count is. No accuracy before the count is full."""
    if not standing:
        return []
    jobs, by = _cfg()["jobs"], {s["seat"]: s for s in seats}
    roles = {r["id"]: r for r in (rec or {}).get("roles", [])}
    out = []
    n = call["closer"] + call["same"] + call["further"]
    out.append({"who": "chief", "name": "Chief", "job": roles.get("chief", {}).get("job", "Makes the final number."), "stretches": None, "needs": None,
                "did": f"{_n(n, 'final call')} scored: closer than the computers on {call['closer']}, further off on {call['further']}, the same on {call['same']}." if n else "No final call scored yet."})
    for f in (rec or {}).get("forecasters", []):
        s, r = by.get(f["who"], {}), roles.get(f["who"])
        did = r["lines"][0] if r else (f"Proposed {_n(s['moves'], 'change')} to the number. The Chief kept {s['kept']}." if s.get("moves") else "Hasn't proposed a change to the number yet.")
        did = _short(did) if r else did
        out.append({"who": f["who"], "name": f["name"], "job": r["job"] if r else jobs.get(f["who"], ""), "did": did, "stretches": f["stretches"], "needs": f["needs"], "shown": f["shown"],
                    "result": " ".join(x["what"] + "." for x in f.get("strengths") or [] if x["state"] == "held up") or None})
    for k in ("scout", "standards-editor"):
        if k in roles:
            out.append({"who": k, "name": roles[k]["name"], "job": roles[k]["job"], "did": _short(roles[k]["lines"][0]), "stretches": None, "needs": None})
    return out


def _short(line: str) -> str:
    """"It sent back 9 of 13 briefings with 34 fixes. The text…" -> "Sent back 9 of 13 briefings with 34 fixes."; the rest is in the fold."""
    s = line.removeprefix("It ").split(". ")[0].split(", because")[0].rstrip(".") + "."
    return s[0].upper() + s[1:]


def team_row(rec: dict | None) -> dict | None:
    fs = (rec or {}).get("forecasters") or []
    if not fs:
        return None
    most, needs = max(f["stretches"] for f in fs), fs[0]["needs"]
    held = [(f["name"], x) for f in fs for x in f.get("strengths") or [] if x["state"] == "held up"]
    if any(f["shown"] for f in fs):
        verdict = f"{_n(len(held), 'proven difference')} so far" if held else "Nobody proven better yet"
        return _j("team", "The team", verdict, "blue" if held else "none", f"{sum(f['shown'] for f in fs)} of {len(fs)}", "have a full record", rec["why"])
    when = rec["why"].rsplit("about ", 1)[1].rstrip(".") if "that is about " in rec["why"] else None
    return _j("team", "The team", "Too early to rank anyone", "none", f"{most} of {needs}", "stretches of weather checked", f"Scores open at {needs}" + (f", about {when}." if when else "."), "Too early to rank", few=True)


# ----- together -----------------------------------------------------------------------------------


def headline(js: list[dict]) -> tuple[str, str | None]:
    """"""
    by = {j["id"]: j for j in js}
    q, t = (by[k] if by.get(k) and by[k]["num"] else None for k in SAY)
    if not q and not t:
        return "Nothing has been scored yet.", None
    share = lambda j: (lambda a, b: int(a) / int(b))(*j["num"].split(" of "))     # noqa: E731
    if any(j["few"] for j in (q, t) if j):
        out = f"Right on {q['num']} of your questions so far" if q else f"Right on {t['num']} start and stop times so far"
        if q and t:
            out += f", {'but only' if share(t) < 0.5 <= share(q) else 'and'} {t['num']} start and stop times"
        out += "."
    else:
        out = " ".join(f"{HOW[j['tone']]} on {SAY[j['id']]}." for j in (q, t) if j)
    subs = [by["rivals"]["said"]] if by.get("rivals") and by["rivals"].get("said") else []
    bits = ([_n(int(q["num"].split(" of ")[1]), "answer") + " scored"] if q and q["few"] else []) + ([_n(t["storms"], "storm") + " timed"] if t and t["few"] else [])
    if bits:
        subs.append(f"It's early: {' and '.join(bits)}.")
    return out, " ".join(subs) or None


def summary(root: Path, now: datetime, cases: list[dict], mine: list[dict], q: dict, said: list[dict], live: dict) -> dict:
    from bb import recordcard, scoretab, standings, stormscore, watchrate, whereabouts
    try:
        standing = json.loads((root / standings.OUT).read_text())
        rec = recordcard.payload(standing)
    except (OSError, ValueError, KeyError):
        standing = rec = None
    try:
        here = whereabouts.here(now, root=root)
    except Exception:  # noqa: BLE001 - without a place the first one stands in
        here = {}
    versus, models = rivals(root, here, mine), trust(root)
    call = calls(cases, q, ((standing or {}).get("roles") or {}).get("chief", {}).get("against_start"))
    try:
        tracks = storms(stormscore.payload(root, now))
    except Exception:  # noqa: BLE001 - its row only
        tracks = None
    js = [questions(q, mine), rivals_row(versus), call, timing(said), tracks, warnings(live, watchrate.archive(root)), trust_row(models), team_row(rec)]
    js = [j for j in js if j]
    head, sub = headline(js)
    return {"headline": head, "sub": sub, "judgments": js, "rivals": versus, "models": models, "team": team(standing, rec, scoretab.seat_report(root), call)}
