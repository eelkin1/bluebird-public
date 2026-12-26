"""What happened, which airport days were one storm, and whether Claude's snow chances beat the code's (ops/prereg/snow-forecasters.md).

    python -m bb.snowscore [--until YYYY-MM-DD]     reads the saved mornings off the trial's branch and prints the report

The rules are locked, so nothing here is a setting to tune: the numbers below are the file's own words. Practice mornings live in another
folder and are never read. Before the look on 14 April every result says it is too early.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import urllib.request
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode

import numpy as np

from bb import net, snowbranch, snowfreeze
from bb.stormtrack import km

LOOK, HARM = date(2027, 4, 14), date(2027, 3, 1)
STORMS, HARM_STORMS = 60, 30
LINK_KM, MOST_DAYS = 500.0, 3
DRAWS, SEED = 10000, 20270105
HOURS = 20                      # fewer hourly reports than this and an ice day is dropped, unless it already has one
FLAG_WATER, FLAG_F, FLAG_TOTAL = .25, 31.0, .5
ACIS = "https://data.rcc-acis.org/MultiStnData"
ASOS = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
ICE = re.compile(r"^[-+]?(?:VC)?[A-Z]*(?:FZRA|FZDZ|PL)[A-Z]*$")
WET = re.compile(r"^[-+]?(?:SH|TS|BL|DR|FZ|MI|BC|PR)?(?:RA|DZ|SN|SG|PL|IC|GR|GS|UP)+$")


# ----- what happened ----------------------------------------------------------------------------------------------------------
def total(v) -> float | None:
    """One ACIS value in inches: a trace is 0; missing, and totals over more than one day (marked A, or S for the days they cover), are None."""
    v = str(v).strip()
    if v == "T":
        return 0.0
    return float(v) if re.fullmatch(r"\d+(\.\d+)?", v) else None


def snowfall(a: date, b: date, post=None) -> dict[tuple[str, str], str]:
    """{(airport, date): the climate record's own text}."""
    codes = snowfreeze.codes()
    body = json.dumps({"sids": ["K" + c for c in codes], "sdate": str(a), "edate": str(b), "elems": [{"name": "snow"}], "meta": ["sids"]}).encode()

    def ask(u, x):
        with urllib.request.urlopen(urllib.request.Request(u, x, {"Content-Type": "application/json"}), timeout=120) as r:  # noqa: S310
            return r.read()
    out = {}
    for s in json.loads((post or ask)(ACIS, body))["data"]:
        code = next(x.split()[0][1:] for x in s["meta"]["sids"] if x.split()[1] == "5")
        for n, r in enumerate(s["data"]):
            out[code, str(a + timedelta(days=n))] = str(r[0][0] if isinstance(r[0], list) else r[0])
    return out


def reports(a: date, b: date, get=None) -> list[dict]:
    """Every hourly and special report at the airports, as text, with its temperature and the hour's water."""
    q = [("station", c) for c in snowfreeze.codes()] + [("data", x) for x in ("tmpf", "p01i", "metar")]
    q += [("sts", f"{a}T00:00Z"), ("ets", f"{b + timedelta(days=2)}T00:00Z"), ("tz", "UTC"), ("format", "onlycomma"), ("missing", "M"), ("trace", "0.0001"), ("report_type", "3"), ("report_type", "4")]
    raw = (get or (lambda u: net.default().get(u, cache=False, timeout=300)))(f"{ASOS}?{urlencode(q)}")
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"))))


def weather(metar: str) -> list[str]:
    """The present-weather groups of a report's body: never its remarks, where PL and FZRA also turn up as times something began."""
    return [w for w in metar.split(" RMK ")[0].split()[2:] if WET.match(w)]


def by_day(R: list[dict]) -> dict[tuple[str, str], dict]:
    """{(airport, local standard date): {"hours": hourly reports, "ice": whether any names freezing rain, freezing drizzle or sleet, "cold_snow": in of water in hours of snow alone at 31 F or colder}}."""
    zone = {p[0]: snowfreeze.window(date(2027, 1, 5), p[5])[0].hour for p in snowfreeze.cfg()["places"]}
    out, hour = {}, {}
    for r in R:
        t = datetime.fromisoformat(r["valid"]).replace(tzinfo=UTC)
        day = str((t - timedelta(hours=zone[r["station"]])).date())
        d = out.setdefault((r["station"], day), {"hours": set(), "ice": False, "cold_snow": 0.0})
        w = weather(r["metar"])
        d["ice"] |= any(ICE.match(x) for x in w)
        d["hours"].add(t.hour)
        # an hour's water is told by its last routine report; what fell in it, by all of them
        h = hour.setdefault((r["station"], day, t.replace(minute=0)), {"kinds": set(), "f": [], "p": 0.0})
        h["kinds"] |= {re.sub(r"^[-+]", "", x) for x in w}
        if r["tmpf"] != "M":
            h["f"].append(float(r["tmpf"]))
        if r["p01i"] != "M":
            h["p"] = max(h["p"], float(r["p01i"]))
    for (st, day, _), h in hour.items():
        if h["kinds"] & {"SN", "SHSN"} and h["kinds"] <= {"SN", "SHSN", "BLSN", "DRSN", "SG"} and h["f"] and max(h["f"]) <= FLAG_F:
            out[st, day]["cold_snow"] += h["p"]
    return {k: {**v, "hours": len(v["hours"])} for k, v in out.items()}


def iced(d: dict | None) -> bool | None:
    return None if d is None or (d["hours"] < HOURS and not d["ice"]) else d["ice"]


# ----- one storm --------------------------------------------------------------------------------------------------------------
def storms(days: list[tuple[str, str]]) -> dict[tuple[str, str], int]:
    """{(airport, date): storm number}, from the in-doubt airport days alone. Two belong together within 500 km on the same or neighbouring
    days, links chain, and a chain longer than three days is cut: its first three days stand, and what is left is grouped afresh."""
    P = snowfreeze.points()
    N = sorted({(a, date.fromisoformat(d).toordinal()) for a, d in days}, key=lambda x: (x[1], x[0]))
    out: dict = {}

    def chains(S: list) -> list[list]:
        left, got = set(S), []
        for n in S:
            if n not in left:
                continue
            left.remove(n)
            c, q = [n], [n]
            while q:
                x = q.pop()
                for y in sorted(left):
                    if abs(x[1] - y[1]) <= 1 and km(*P[x[0]], *P[y[0]]) <= LINK_KM:
                        left.remove(y)
                        c.append(y)
                        q.append(y)
            got.append(sorted(c, key=lambda x: (x[1], x[0])))
        return got
    todo, n = chains(N), 0
    while todo:
        c = todo.pop(0)
        if c[-1][1] - c[0][1] < MOST_DAYS:
            n += 1
            out |= {(a, str(date.fromordinal(d))): n for a, d in c}
            continue
        cut = c[0][1] + MOST_DAYS
        todo = chains([x for x in c if x[1] < cut]) + chains([x for x in c if x[1] >= cut]) + todo
    return out


# ----- the saved mornings -----------------------------------------------------------------------------------------------------
def mornings(read=snowbranch.read, names=snowbranch.names) -> list[dict]:
    """Every real morning whose answers are in: its rows, questions and answers."""
    have, out = set(names("mornings/")), []
    for d in sorted({n.split("/")[1] for n in have}):
        F = [f"mornings/{d}/{x}.json" for x in ("start", "questions", "answers")]
        if F[0] not in have:
            continue
        got = {f: json.loads(b) for f, b in read([f for f in F if f in have]).items()}
        out.append({"day": f"{d[:4]}-{d[4:6]}-{d[6:]}", "start": got[F[0]], "questions": got.get(F[1], []), "answers": got.get(F[2])})
    return out


def table(M: list[dict]) -> list[dict]:
    """One line a question asked and answered. A morning without answers from the first forecaster is lost for everyone."""
    out = []
    for m in M:
        if not m["answers"] or "answers" not in m["answers"].get("words", {}):
            continue
        by = {(r["place"], r["date"]): r for r in m["start"]["rows"]}
        for q in m["questions"]:
            r, say = by[q["place"], q["date"]], lambda k: (m["answers"].get(k, {}).get("answers") or {}).get(q["id"], {}).get("chance")
            out.append({"morning": m["day"], **{k: q[k] for k in ("kind", "place", "date", "ahead")}, "code": q["start"], "words": say("words"), "pictures": say("pictures"),
                        "half": (q["start"] + say("words")) / 2, "blend": r["ice_blend" if q["kind"] == "ice" else "blend"], "center": r.get("center") if q["kind"] == "snow" else None})
    return out


# ----- the score --------------------------------------------------------------------------------------------------------------
def compare(T: list[dict], a: str, b: str = "code") -> dict | None:
    """How much smaller `a`'s squared miss is than `b`'s, over the days both have, with the 90% range from redrawing whole storms."""
    T = [t for t in T if t.get(a) is not None and t.get(b) is not None]
    if not T:
        return None
    ids = sorted({t["storm"] for t in T})
    k = {s: i for i, s in enumerate(ids)}
    A, B = np.zeros(len(ids)), np.zeros(len(ids))
    for t in T:
        A[k[t["storm"]]] += (t[a] - t["y"]) ** 2
        B[k[t["storm"]]] += (t[b] - t["y"]) ** 2
    W = np.random.default_rng(SEED).multinomial(len(ids), np.full(len(ids), 1 / len(ids)), size=DRAWS)
    sa, sb = W @ A, W @ B
    ok = sb > 0
    lo, hi = np.quantile(1 - sa[ok] / sb[ok], (.05, .95)) if ok.any() else (np.nan, np.nan)
    return {"days": len(T), "storms": len(ids), "miss": A.sum() / len(T), "other": B.sum() / len(T), "better": 1 - A.sum() / B.sum() if B.sum() else 0.0, "range": (float(lo), float(hi))}


def verdict(c: dict | None, today: date) -> str:
    n = c["storms"] if c else 0
    if today < LOOK:
        if today >= HARM and n >= HARM_STORMS and c["range"][1] < 0:
            return "STOP: harm. The whole 90% range is on the worse side, so Claude stops changing snow numbers."
        return "Too early to say."
    if n < STORMS:
        return f"No verdict: {n} storms, and {STORMS} are needed. The count goes on from 1 November 2027."
    if c["better"] > 0 and c["range"][0] > 0:
        return "Claude keeps a say on snow."
    return "Claude stops changing snow numbers and keeps the briefings and warnings."


def score(M: list[dict], snow: dict, obs: dict, today: date) -> dict:
    """Everything the locked rules ask for, as numbers."""
    T = table(M)
    S = [t for t in T if t["kind"] == "snow"]
    G = storms([(t["place"], t["date"]) for t in S])                    # grouped before any total is looked at
    I = [t for t in T if t["kind"] == "ice"]
    GI = storms([(t["place"], t["date"]) for t in I])
    asked, missed = {}, {}
    for t in S:
        t["storm"], v = G[t["place"], t["date"]], total(snow.get((t["place"], t["date"]), "M"))
        t["y"] = None if v is None else float(v >= snowfreeze.cfg()["line_in"])
        t["doubtful"] = v is not None and v < FLAG_TOTAL and (obs.get((t["place"], t["date"])) or {"cold_snow": 0})["cold_snow"] >= FLAG_WATER
        asked[t["place"]] = asked.get(t["place"], 0) + 1
        missed[t["place"]] = missed.get(t["place"], 0) + (v is None)
    for t in I:
        t["storm"], y = GI[t["place"], t["date"]], iced(obs.get((t["place"], t["date"])))
        t["y"] = None if y is None else float(y)
    S, I = [t for t in S if t["y"] is not None], [t for t in I if t["y"] is not None]
    gaps = sorted(p for p in asked if missed[p] * 10 > asked[p])
    size = {}
    for t in S:
        size[t["storm"]] = size.get(t["storm"], 0) + 1
    big = max(size, key=lambda s: (size[s], -s)) if size else None
    main = compare(S, "words")
    pics = compare(S, "pictures", "words")
    return {"storms": len(size), "days": len(S), "lost": [m["day"] for m in M if any(r["doubt"] for r in m["start"]["rows"]) and not (m["answers"] and "answers" in m["answers"].get("words", {}))],
            "main": main, "verdict": verdict(main, today), "pictures": pics,
            "keep_pictures": None if today < LOOK or not pics or pics["storms"] < STORMS else bool(pics["better"] > 0 and pics["range"][0] > 0),
            "beside": {"half-size moves": compare(S, "half"), "with pictures": compare(S, "pictures"), "National Blend (tomorrow only)": compare([t for t in S if t["ahead"] == 1], "blend"),
                       "Weather Service": compare(S, "center"), "Claude without the largest storm": compare([t for t in S if t["storm"] != big], "words"),
                       "Claude without doubtful totals": compare([t for t in S if not t["doubtful"]], "words"), "Claude without airports with gaps": compare([t for t in S if t["place"] not in gaps], "words")},
            "changed": sum(abs(t["words"] - t["code"]) >= .005 for t in S), "gaps": gaps, "doubtful": [(t["place"], t["date"]) for t in S if t["doubtful"]],
            "ice": {"days": len(I), "yes": sum(t["y"] for t in I), **{k: compare(I, k) for k in ("words", "pictures", "blend")}}}


def text(r: dict, today: date) -> str:
    f = lambda c: "nothing to compare" if not c else f"{100 * c['better']:+.1f}% (90% range {100 * c['range'][0]:+.1f} to {100 * c['range'][1]:+.1f}), {c['days']} airport days, {c['storms']} storms; squared miss {c['miss']:.4f} against {c['other']:.4f}"  # noqa: E731
    out = [f"# Snow trial, scored {today}", "", f"**{r['verdict']}**", "", f"{r['storms']} storms, {r['days']} airport days graded. Plus means a smaller miss than the code's.", "",
           f"- Claude, without pictures: {f(r['main'])}", f"- Pictures against no pictures: {f(r['pictures'])}" + ("" if r["keep_pictures"] is None else " Pictures stay." if r["keep_pictures"] else " Pictures go."),
           f"- Claude changed the code's number on {r['changed']} of {r['days']} days", "", "Beside it, deciding nothing:"]
    out += [f"- {k}: {f(c)}" for k, c in r["beside"].items()]
    out += ["", f"Ice and sleet, no verdict this winter: {r['ice']['days']} airport days, {r['ice']['yes']:.0f} with some.", f"- Claude: {f(r['ice']['words'])}", f"- with pictures: {f(r['ice']['pictures'])}", f"- National Blend: {f(r['ice']['blend'])}", "",
            f"Lost mornings: {', '.join(r['lost']) or 'none'}. Airports missing more than one in ten days: {', '.join(r['gaps']) or 'none'}. Doubtful totals: {', '.join(f'{a} {d}' for a, d in r['doubtful']) or 'none'}."]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bb.snowscore")
    ap.add_argument("--until", type=date.fromisoformat, default=None, help="grade days up to this one (yesterday)")
    a = ap.parse_args(argv)
    today = datetime.now(UTC).date()
    end = a.until or today - timedelta(days=1)
    M = mornings()
    if not M:
        print("No real morning is in yet.")
        return 0
    first = min(date.fromisoformat(m["day"]) for m in M)
    for m in M:
        m["questions"] = [q for q in m["questions"] if q["date"] <= str(end)]
    print(text(score(M, snowfall(first, end), by_day(reports(first, end)), today), today))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
