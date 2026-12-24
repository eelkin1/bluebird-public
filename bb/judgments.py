"""`summary(...)` goes into `scorecard/proof/latest`. It scores nothing: it reads what bb.proof, bb.watchrate, bb.modelrecord and
bb.recordcard already counted and says it once. Rules: a verdict is "so far" until there is enough behind it
(config/deskroom.yaml `scorecard.judge`); Bluebird is called better or worse than the computers only when bb.recordcard's own rule
says so; no forecaster is judged before the count in ops/prereg/forecaster-records.md.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from bb import config, modelrecord, units

TIMING = ("start", "stop", "mostly")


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


# ----- the six ------------------------------------------------------------------------------------
def questions(q: dict, mine: list[dict]) -> dict:
    from bb import proof
    n, right, few = q["leaned"], q["right"], q["leaned"] < _cfg()["judge"]["questions_min"]
    if not n:
        return _j("questions", "Your questions", "None scored yet", "none", None, None, "Each one is scored once its time is up.")
    tone = grade(right, n)
    verdict = {"green": "Mostly right", "amber": "Right about half the time" if right * 2 <= n + 1 else "More right than wrong", "red": "More wrong than right"}[tone]
    if right == n:
        verdict = "Right every time"
    wrong = sorted((c["date"] for c in mine if mark(c) == "wrong"), reverse=True)
    ev = "No misses yet." if not wrong else f"One miss, {proof._day(wrong[0])}." if len(wrong) == 1 else f"{len(wrong)} misses, the last on {proof._day(wrong[0])}."
    return _j("questions", "Your questions", verdict + (" so far" if few else ""), tone, f"{right} of {n}", "right", ev, few=few, marks=[mark(c) for c in mine if mark(c) != "skipped"][::-1])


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
    ev = (f"Beside the official forecast, on {_n(q['called'], 'question')}: it was right on {q['they_right']}, Bluebird on {q['we_right']}." if q["called"]
          else "No official forecast was saved beside one yet.")
    return _j("calls", "Final calls", verdict, tone, f"{closer} of {len(got)}", "closer than the computers", ev, short, few=not enough, closer=closer, same=same, further=further)


def timing(said: list[dict]) -> dict:
    from bb import proof
    got = [r for r in said if r["kind"] in TIMING and r.get("right") is not None]
    if not got:
        return _j("timing", "Timing", "None checked yet", "none", None, None, "When rain or snow starts and stops, checked against the airports.")
    right, storms = sum(bool(r["right"]) for r in got), proof._storms(got)
    tone, few = grade(right, len(got)), storms < _cfg()["judge"]["storms_min"]
    verdict = {"green": "Good on start and stop times", "amber": "Mixed on start and stop times", "red": "Weak on start and stop times"}[tone] + (" so far" if few else "")
    short = verdict.replace(" on start and stop times", "")
    ev = "All from one storm." if storms == 1 else f"From {storms} storms."
    dry = [r for r in said if r["kind"] == "dry" and r.get("right") is not None]
    if dry:
        ev += f" Dry days: right {sum(bool(r['right']) for r in dry)} of {len(dry)}."
    return _j("timing", "Timing", verdict, tone, f"{right} of {len(got)}", "right", ev, short, few=few, storms=storms)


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
    return _j("warnings", "Warnings", verdict, tone, f"{over - false} of {over}", "came true", ev, "No misses so far" if tone == "green" and few else None, few=few)


def near(lat: float | None, lon: float | None) -> tuple[str, float | None]:
    """"""
    from bb import anyplace
    places, reg = _cfg()["models"]["places"], config.load("places")["places"]
    if lat is None or lon is None:
        return next(iter(places)), None
    far = {st: anyplace.km(lat, lon, float(reg[st.lower()]["lat"]), float(reg[st.lower()]["lon"])) for st in places}
    best = min(far, key=far.get)
    return best, far[best]


def _names(ns: list[str]) -> str:
    return ns[0] if len(ns) == 1 else ", ".join(ns[:-1]) + " and " + ns[-1]


def models(root: Path, here: dict, season: str) -> dict | None:
    """Every place and season as the page shows it: the models closest first, with the way each one leans."""
    c = _cfg()["models"]
    try:
        rec = json.loads((root / modelrecord.OUT).read_text())
    except (OSError, ValueError):
        return None
    st, km = near(here.get("lat"), here.get("lon"))
    cells: dict[str, dict] = {}
    for p, seasons in rec["places"].items():
        for s, x in seasons.items():
            rows = []
            for m in x["models"]:
                lean = [f"Reads {k} about {abs(_f(m[k]['bias_k'])):.0f}°F too {'warm' if m[k]['bias_k'] > 0 else 'cold'}." for k in ("highs", "lows") if abs(m[k]["bias_k"]) >= c["lean_k"]]
                rows.append({"id": m["id"], "name": c["names"][m["id"]], "off_f": _f(m["off_k"]), "off": _off(m["off_k"]), "highs": _off(m["highs"]["off_k"]), "lows": _off(m["lows"]["off_k"]),
                             "near": f"Within 3°F on {round(100 * m['near_share'])} of 100 forecasts.", "lean": " ".join(lean) or "No steady lean warm or cold."})
            when = c["seasons"].get(s)
            place = c["places"][p]
            first, second = rows[0]["name"], rows[1]["name"]
            line = (f"{first} was clearly the closest at {place}" if x["clear"] else f"{first} and {second} were about even at {place}") + (f" in {when}." if when else " over the whole year.")
            best = {k: min(x["models"], key=lambda m, k=k: (m[k]["off_k"], m["id"]))["id"] for k in ("highs", "lows")}
            cells.setdefault(p, {})[s] = {"line": line, "clear": x["clear"], "forecasts": x["forecasts"], "models": rows,
                                          "best": f"Closest on highs: {c['names'][best['highs']]}. On lows: {c['names'][best['lows']]}." if best["highs"] != best["lows"] else f"{c['names'][best['highs']]} was closest on both highs and lows."}
    years = _names([str(y) for y in rec["years"]])
    return {"place": st, "near": km is not None and km <= c["within_km"], "season": season, "places": [{"id": k, "name": v} for k, v in c["places"].items() if k in cells],
            "seasons": [{"id": k, "name": v.title()} for k, v in c["seasons"].items()] + [{"id": "all", "name": "All year"}], "cells": cells,
            "how": f"Every high and low in {years}, forecast 1 and 2 days ahead and scored on the same days. Each model is scored as it comes, before Bluebird corrects it. "
            f"The {c['names']['gefs']} and the {c['names']['ecmwf']} give a temperature every few hours, so they can miss a day's peak and look colder on highs than they are.",
            "caution": f"Google made {c['names']['wn3']}'s old forecasts again this year, which may flatter it. This winter's live scores will settle it."}


def trust(m: dict | None) -> dict | None:
    x = m and m["cells"].get(m["place"], {}).get(m["season"])
    if not x or len(x["models"]) < 2:
        return None
    names = {p["id"]: p["name"] for p in m["places"]}
    a, b = x["models"][0], x["models"][1]
    season = next(s["name"].lower() for s in m["seasons"] if s["id"] == m["season"])
    where = f"{names[m['place']]} {season}s" if m["near"] else f"{season}s at {names[m['place']]}, the nearest place with a record"
    verdict = f"{a['name']} is the closest" if x["clear"] else f"{a['name']} and {b['name']} are about even"
    ev = f"On past {where}. Next is {b['name']}, {b['off']} off." if x["clear"] else f"On past {where}."
    if a["id"] == "wn3" or (not x["clear"] and b["id"] == "wn3"):
        ev += " WeatherNext's old scores may flatter it."
    return _j("models", "Which model to trust", verdict, "blue", a["off"], "typical miss", ev, f"{a['name']} is closest" if x["clear"] else None)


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
SAY = {"questions": "what will happen", "timing": "when it starts and stops"}
HOW = {"green": "Good", "amber": "Mixed", "red": "Weak"}


def headline(js: list[dict]) -> tuple[str, str | None]:
    """"""
    by = {j["id"]: j for j in js}
    got = [by[k] for k in SAY if by.get(k) and by[k]["tone"] in HOW]
    if not got:
        return "Nothing has been scored yet.", None
    if len({j["tone"] for j in got}) == 1:
        out = f"{HOW[got[0]['tone']]} so far on {' and '.join(SAY[j['id']] for j in got)}."
    else:
        out = " ".join(f"{HOW[j['tone']]}{' so far' if i == 0 else ''} on {SAY[j['id']]}." for i, j in enumerate(got))
    q, t = by.get("questions"), by.get("timing")
    if not any(j.get("few") for j in got):
        return out.replace(" so far", ""), None
    bits = ([f"{_n(int(q['num'].split(' of ')[1]), 'answer')} scored"] if q and q["num"] else []) + ([f"{_n(t['storms'], 'storm')} timed"] if t and t.get("storms") else [])
    return out, f"It's early: {' and '.join(bits)}."


def summary(root: Path, now: datetime, cases: list[dict], mine: list[dict], q: dict, said: list[dict], live: dict) -> dict:
    from bb import recordcard, scoretab, standings, watchrate, whereabouts, yrframe
    try:
        standing = json.loads((root / standings.OUT).read_text())
        rec = recordcard.payload(standing)
    except (OSError, ValueError, KeyError):
        standing = rec = None
    try:
        here = whereabouts.here(now, root=root)
    except Exception:  # noqa: BLE001 - without a place the first one stands in
        here = {}
    m = models(root, here, yrframe.season(now.date()))
    call = calls(cases, q, ((standing or {}).get("roles") or {}).get("chief", {}).get("against_start"))
    js = [questions(q, mine), call, timing(said), warnings(live, watchrate.archive(root)), trust(m), team_row(rec)]
    js = [j for j in js if j]
    head, sub = headline(js)
    return {"headline": head, "sub": sub, "judgments": js, "models": m, "team": team(standing, rec, scoretab.seat_report(root), call)}
