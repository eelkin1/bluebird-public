"""The scores, exactly as study/PLAN.md sets them.
Rain, and the one yes-or-no question on tomorrow's high: the squared miss, (chance - what happened) squared.
Highs and lows: the quantile score of the 10, 50 and 90% points, in degrees. The Blend publishes these very numbers, so nothing of its is converted.
Smaller is better for both. Ranges redraw whole blocks of 7, 14 and 28 days, and the widest of the three is the one used."""
import json
from collections import defaultdict
from datetime import date, datetime

import answers
import numpy as np
import rival
from lib import CFG, DATA, pages, read, when
from outcomes import airport, happened
from places import BY

from bb import baseline

QS = (.1, .5, .9)
NAMES = {"rain": "rain", "heavy": "a quarter inch or more", "temps": "highs and lows"}
STEPS = {"a": "the Blend's 13Z run", "b": "the first trained code", "c": "the upgraded trained code", "d": "forecasters starting from it, no person's words", "e": "forecasters starting from it, with the words"}
TEAMS = {"d": ("numbers-opus", "numbers-sonnet"), "e": ("text-opus", "text-sonnet")}
RULES = {"full": "their full moves", "half": "half of each move", "cap": "each move capped"}


def miss(form, p, y, line=None) -> float:
    if form == "points":
        return 2 * sum(max(q * (y - v), (q - 1) * (y - v)) for q, v in zip(QS, p)) / 3
    return (p - (y >= (line - 1e-9 if form == "chance" else line - .5))) ** 2


def above(q, x):
    """The chance of `x` or more from five published points."""
    p = baseline.cdf_from_percentiles(q, x)
    return None if p is None else 1 - p


def published(x, q) -> dict:
    """Every source's own answer to a question, from the table of numbers."""
    get = lambda k: None if (v := x.get(k)) is None or np.isnan(v) else float(v)  # noqa: E731
    if q["form"] == "chance":
        return {"blend": get("blend_new"), "blend-07": get("blend_07"), "blend-13": get("blend_13"), "blend-19": get("blend_19"), "nws": get("nws"), "american": get("gefs_wet" if q["kind"] == "rain" else "gefs_quarter"), "european": get("ec_wet" if q["kind"] == "rain" else "ec_quarter")}
    out = {}
    for name, run in (("blend", "07"), ("blend-13", "13"), ("blend-19", "19")):
        five = {m: get(f"blend_{run}_{m}") for m in (10, 25, 50, 75, 90)}
        if None in five.values():
            continue
        if q["form"] == "points":
            out[name] = [five[10], five[50], five[90]]
        else:
            out[name] = above(five, q["line"] - .5)
            m, s = get(f"blend_{run}_mean"), get(f"blend_{run}_sd")
            if name == "blend" and m is not None and s:
                out["blend-bell"] = 1 - baseline.NormalDist(m, max(s, .5)).cdf(q["line"] - .5)
    if q["form"] == "points":
        for name, k in (("american", "gefs"), ("european", "ec")):
            v = [get(f"{k}_{m}") for m in (10, 50, 90)]
            out[name] = None if None in v else v
    return out


def average(form, vals):
    return [float(np.mean(v)) for v in zip(*vals)] if form == "points" else float(np.mean(vals))


def table_rows() -> dict:
    """{(kind, stamp, place, days ahead): the sources' numbers}."""
    out = {}
    for kind in CFG["leads"]:
        T = rival.load(kind)
        cols = [c for c in T["X"] if c.startswith(("blend", "nws", "gefs", "ec"))]
        for i, k in enumerate(zip(T["stamp"].tolist(), T["place"].tolist(), T["days"].tolist())):
            out[(kind, *k)] = {c: T["X"][c][i] for c in cols}
    return out


def tempered(form, start, to, rule):
    """A forecaster's number under a rule: its full move from the code's number, half of it, or no more than the cap."""
    top = CFG["cap"]["degrees" if form == "points" else "chance"]
    one = lambda a, b: a + (b - a if rule == "full" else .5 * (b - a) if rule == "half" else max(-top, min(top, b - a)))  # noqa: E731
    return [one(a, b) for a, b in zip(start, to)] if form == "points" else one(start, to)


def rows(stage=1) -> list[dict]:
    """One row per question with an outcome: every step's answer, and how far each missed."""
    table, out, rule = table_rows(), [], CFG["verdict_rule"]
    for p in pages(stage):
        pid = p["id"]
        if not (DATA / "keys" / f"{pid}.json").exists() or not (K := answers.key(pid)).get("default"):
            continue
        A = {a: x for a in CFG["arms"] if (x := answers.answer(pid, a))}
        why = {a: answers.moves(pid, a, read(answers.path(pid, a))) for a in A}
        for q in K["questions"]:
            y = happened(q["kind"], airport(q["place"]), *(datetime.fromisoformat(q[x]) for x in "ab"))
            if y is None:
                continue
            f = q["form"]
            P = {n: v for n, v in published(table[q["kind"], p["stamp"], q["place"], q["days"]], q).items() if v is not None}
            num = lambda v, f=f: [float(x) for x in v] if f == "points" else float(v)  # noqa: E731
            P["c"] = num(K["default"][q["id"]])
            if q["id"] in K.get("old", {}):
                P["b"] = num(K["old"][q["id"]])
            if "blend-13" in P:
                P["a"] = P["blend-13"]
            for a, x in A.items():
                P |= {f"{a} {r}": tempered(f, P["c"], x[q["id"]], r) for r in RULES}
            for s, who in TEAMS.items():
                if all(w in A for w in who):
                    P |= {f"{s} {r}": average(f, [P[f"{w} {r}"] for w in who]) for r in RULES}
                    P[s] = P[f"{s} {rule}"]
            r = {"page": pid, "day": when(p["stamp"]).date().toordinal(), "month": p["stamp"][:6], "y": y, "P": P, "family": "line" if f == "line" else q["kind"] if f == "chance" else "temps",
                 **{x: q.get(x) for x in ("id", "place", "kind", "days", "form", "line", "region")}, "miss": {n: miss(f, v, y, q.get("line")) for n, v in P.items()},
                 "taught": K.get("learned_from", 0), "because": {a: M[q["id"]][1] or "none given" for a, M in why.items() if q["id"] in M}}
            if f != "line":
                r |= {m: q["id"] in K[m] for m in ("hard", "wide", "unsure")}
            out.append(r)
    return out


def gap(form, P) -> float | None:
    """How far apart the Blend and the two families of members stand, known before the weather happens."""
    v = [P.get(k) for k in ("blend", "american", "european")]
    v = [None if x is None else x[1] if form == "points" else x for x in v]
    return None if None in v else max(v) - min(v)


def hard(table, asked) -> dict:
    """{page: {"hard": [...], "wide": [...], "unsure": [...]}}, sealed with the pages before any forecast. Only numbers that were out at the cut-off are read, never an outcome.
    hard: the fifth of each kind of question, day ahead by day ahead, where the Blend, the American and the European members stand furthest apart. This is the one the verdicts use.
    wide: the fifth where the Blend's own 10 to 90% range is widest (highs and lows). unsure: the Blend's chance is between 25 and 75% (rain)."""
    by, out = defaultdict(list), {p["id"]: {"hard": [], "wide": [], "unsure": []} for p in asked}
    for p in asked:
        for q in answers.key(p["id"])["questions"]:
            if q["form"] == "line":
                continue
            P, k = published(table[q["kind"], p["stamp"], q["place"], q["days"]], q), (p["id"][-1], q["kind"], q["days"])
            k = ("main" if k[0] in "AB" else k[0], *k[1:])
            if (g := gap(q["form"], P)) is not None:
                by["hard", *k].append((g, p["id"], q["id"]))
            if q["form"] == "points" and P.get("blend"):
                by["wide", *k].append((P["blend"][2] - P["blend"][0], p["id"], q["id"]))
            if q["form"] == "chance" and P.get("blend") is not None and .25 <= P["blend"] <= .75:
                out[p["id"]]["unsure"].append(q["id"])
    for (name, *_), S in by.items():
        for _, pid, qid in sorted(S, reverse=True)[:round(CFG["hard_share"] * len(S))]:
            out[pid][name].append(qid)
    return out


# ----- comparing two of them ----------------------------------------------------------------------
def blocks(day, val, count, level=None):
    """The range of a mean when whole blocks of days are redrawn: the widest of the block lengths. None with under 40 mornings."""
    if len(set(day)) < 40:
        return None
    t0, n = min(day), max(day) - min(day) + 1
    V = np.zeros((n, 2))
    np.add.at(V, (np.asarray(day) - t0, 0), val)
    np.add.at(V, (np.asarray(day) - t0, 1), count)
    a, best = (1 - (level or CFG["range_level"])) / 2, None
    for L in CFG["block_days"]:
        rng = np.random.default_rng(20261226)
        C = np.concatenate([np.zeros((1, 2)), np.cumsum(np.concatenate([V, V[:L]]), 0)])
        B = C[L:L + n] - C[:n]                                 # the sum of every block of L days, going round the end
        s = B[rng.integers(0, n, (6000, round(n / L)))].sum(1)
        s = s[s[:, 1] > 0]
        lo, hi = np.quantile(s[:, 0] / s[:, 1], [a, 1 - a])
        if best is None or hi - lo > best[1] - best[0]:
            best = [float(lo), float(hi)]
    return best


LATER = lambda r: r["days"] >= 1 and r["family"] in NAMES  # noqa: E731
HARD = lambda r: LATER(r) and r["hard"]  # noqa: E731
FAM = lambda fam, keep=LATER: lambda r: keep(r) and r["family"] == fam  # noqa: E731


def versus(R, a, b, keep=LATER) -> dict | None:
    """How much smaller a's miss is than b's, in percent, on the questions both answered. With several kinds of question, each kind counts the same: squared misses and degrees can't be added, percents can."""
    S = [r for r in R if a in r["miss"] and b in r["miss"] and keep(r)]
    if not S:
        return None
    by = defaultdict(list)
    for r in S:
        by[r["family"]].append(r["miss"][b])
    if not all(sum(v) for v in by.values()):
        return None
    w = {f: 100 * len(S) / (len(by) * sum(v)) for f, v in by.items()}
    d = [w[r["family"]] * (r["miss"][b] - r["miss"][a]) for r in S]
    return {"gain": float(np.mean(d)), "range": blocks([r["day"] for r in S], d, [1] * len(S)), "questions": len(S), "mornings": len({r["day"] for r in S}), "places": len({r["place"] for r in S})}


def verdict(v) -> str:
    if v is None or v["range"] is None:
        return "not enough data"
    return "yes" if v["range"][0] > 0 else "no, worse" if v["range"][1] < 0 else "can't tell"


MAIN = [("Does the first trained code beat a Blend run newer than anything it read?", "b", "a", LATER), ("Did the upgrade make the trained code better?", "c", "b", LATER),
        ("Do forecasters improve on the upgraded code's numbers, without a person's words?", "d", "c", LATER), ("Do a person's words make those forecasters better?", "e", "d", LATER),
        ("With everything, do forecasters improve on the upgraded code?", "e", "c", LATER), ("And on the hardest fifth of the questions alone?", "e", "c", HARD)]


def main_results(R) -> list[dict]:
    return [{"n": n, "question": q, "a": a, "b": b, "verdict": verdict(v := versus(R, a, b, k)), **(v or {}), "each": {f: versus(R, a, b, FAM(f, k)) for f in NAMES}} for n, (q, a, b, k) in enumerate(MAIN, 1)]


def reading(R) -> str:
    """What the numbers say the desk has, by the plan's table. A line counts only when its comparison is clear."""
    v = {m["n"]: m["verdict"] for m in main_results(R)}
    newer = verdict(versus(R, "d", "a"))
    if v[3] == "yes":
        return "Forecasters add skill to the best code we have, without reading anyone's words" + (", and also beat the newer Blend: real reasoning over the numbers." if newer == "yes" else ".")
    if v[5] == "yes" and v[4] == "yes":
        return "Forecasters add skill by reading people: the words are what helps."
    if v[5] == "yes":
        return "With everything on the page forecasters add skill, but the study can't say whether the words are why."
    if v[6] == "yes":
        return "Forecasters add skill on the hardest fifth only: let them override there, and let the code stand elsewhere."
    return "No clear sign that forecasters improve the code's numbers. Let code make them, and keep the forecasters for the written briefing and the warnings."


def line(v) -> str:
    if v is None:
        return "no data | |"
    return f"{v['gain'] + 0:+.1f}% | " + (f"{v['range'][0]:+.1f} to {v['range'][1]:+.1f}" if v["range"] else "too few mornings") + f" | {v['questions']} questions, {v['mornings']} mornings, {v['places']} airports"


HEAD = "| | smaller miss by | range | evidence |\n|---|---|---|---|"


def tables(R) -> str:
    """The main questions first; everything after them is a clue, not a verdict."""
    rule = CFG["verdict_rule"]
    T = [f"The steps: {'; '.join(f'({k}) {v}' for k, v in STEPS.items())}. Forecasters are scored on {RULES[rule]}, the rule chosen beforehand.\n",
         "## The main questions, one to four days ahead\n", "| | question | answer | smaller miss by | range | evidence | rain | a quarter inch | highs and lows |\n|---|---|---|---|---|---|---|---|---|"]
    T += [f"| {m['n']} | {m['question']} ({m['b']} to {m['a']}) | **{m['verdict']}** | {line(m if 'gain' in m else None)} | " + " | ".join("no data" if x is None else f"{x['gain']:+.1f}%" + (f" ({x['range'][0]:+.1f} to {x['range'][1]:+.1f})" if x["range"] else "") for x in m["each"].values()) + " |" for m in main_results(R)]
    T += ["\n## What the numbers say\n", reading(R)]

    def block(title, items, note=""):
        T.extend([f"\n## {title}\n" + (f"\n{note}\n" if note else ""), HEAD])
        T.extend(f"| {name} | {line(v)} |" for name, v in items)
    kinds = [("all three kinds", LATER), *((n, FAM(f)) for f, n in NAMES.items())]
    block("Every step against the Blend at the cut-off", [(f"({s}), {n}", versus(R, s, "blend", k)) for s in STEPS for n, k in kinds])
    block("Every step against the Blend's 13Z run", [(f"({s}), {n}", versus(R, s, "a", k)) for s in "bcde" for n, k in kinds])
    block("The forecasters' moves under each rule, against the code they started from", [(f"({s}), {what}, {n}", versus(R, f"{s} {r}", "c", k)) for s in "de" for r, what in RULES.items() for n, k in kinds],
          f"The verdicts use one rule, chosen on the development mornings: {RULES[rule]}. The others are here so a good or bad rule can't hide what the forecasters knew.")
    quiet = lambda r: LATER(r) and not r["hard"]  # noqa: E731
    block("Hard questions and quiet ones, by the list sealed beforehand", [(f"({s}) against (c), {t}, {n}", versus(R, s, "c", k if fam is None else FAM(fam, k))) for s in "de" for t, k in (("the hardest fifth", HARD), ("the other four fifths", quiet)) for fam, n in ((None, "all three kinds"), *NAMES.items())])
    T.append("\n## How often did they change the code's number, and were the changes good?\n\n" + moved(R))
    block("Only the questions where they made a change", [(f"{a}, {what}, {n}", versus(R, f"{a} {r}", "c", lambda q, a=a, k=k: k(q) and a in q["because"] and q["because"][a] != "none given")) for a in CFG["arms"] for r, what in RULES.items() for n, k in kinds])
    block("By the reason they gave", [(f"{a}, {why}", versus(R, f"{a} full", "c", lambda q, a=a, why=why: LATER(q) and q["because"].get(a) == why)) for a in CFG["arms"] for why in answers.BECAUSE[CFG["arms"][a]["page"]]])
    block("Each forecaster alone against the code", [(f"{a}, {n}", versus(R, f"{a} {rule}", "c", k)) for a in CFG["arms"] for n, k in kinds])
    block("By days ahead", [(f"({s}) against ({b}), {kind}, {'today' if d == 0 else f'{d} ahead'}", versus(R, s, b, lambda r, k=kind, d=d: r["form"] != "line" and r["kind"] == k and r["days"] == d)) for s, b in (("c", "b"), ("d", "c"), ("e", "c")) for kind, leads in CFG["leads"].items() for d in leads], "Today is in no verdict.")
    cut = date.fromisoformat(CFG["blend_5_1"]).toordinal()
    block("Before and after the Blend's version 5.1 (3 November 2026)", [(f"{w}, ({s}) against ({b})", versus(R, s, b, lambda r, f=f: LATER(r) and f(r))) for w, f in (("before", lambda r: r["day"] < cut), ("after", lambda r: r["day"] >= cut)) for s, b in (("c", "a"), ("c", "b"), ("d", "c"), ("e", "c"))])
    block("While the code had few mornings to learn from, and after", [(f"{w}, ({s}) against ({b})", versus(R, s, b, lambda r, f=f: LATER(r) and f(r))) for w, f in (("20 to 39 mornings", lambda r: r["taught"] < 40), ("40 or more", lambda r: r["taught"] >= 40)) for s, b in (("c", "a"), ("d", "c"), ("e", "c"))],
          "A forecaster's lead that is there only in the first of these is a lead over untaught code.")
    block("By region: (e) against (c)", [(g, versus(R, "e", "c", lambda r, g=g: LATER(r) and r["region"] == g)) for g in sorted({p[5] for p in BY.values()})])
    block("By month: (e) against (c)", [(m, versus(R, "e", "c", lambda r, m=m: LATER(r) and r["month"] == m)) for m in sorted({r["month"] for r in R})])
    T += ["\n## When they said it, how often did it rain? One to four days ahead\n", said(R), "\n## How often did the high or low fall at or below their 10% number, and above their 90% number? Each should be about 10%, the first a little more because degrees are whole\n", inside(R),
          "\n## Do the models remember the weather?\n", memory(), "\n## What was asked and what it used\n", used()]
    return "\n".join(T) + "\n"


def moved(R) -> str:
    out = ["| | of all questions | of the hard ones | reasons given | changes without a reason, not counted | average change of a chance | of a high or low |", "|---|---|---|---|---|---|---|"]
    for a in CFG["arms"]:
        S = [r for r in R if LATER(r) and f"{a} full" in r["P"]]
        if not S:
            continue
        M = [r for r in S if r["because"].get(a, "none given") != "none given"]
        H = [r for r in S if r["hard"]]
        h = sum(r["because"].get(a, "none given") != "none given" for r in H)
        c = [abs(r["P"][f"{a} full"] - r["P"]["c"]) for r in M if r["form"] == "chance"]
        t = [np.mean(np.abs(np.subtract(r["P"][f"{a} full"], r["P"]["c"]))) for r in M if r["form"] == "points"]
        why = ", ".join(f"{k} {sum(r['because'][a] == k for r in M)}" for k in answers.BECAUSE[CFG["arms"][a]["page"]])
        out.append(f"| {a} | {len(M) / len(S):.0%} | {h / max(len(H), 1):.0%} | {why} | {sum(r['because'].get(a) == 'none given' for r in S)} | {f'{100 * np.mean(c):.0f} points' if c else '-'} | {f'{np.mean(t):.1f} F' if t else '-'} |")
    return "\n".join(out)


def said(R) -> str:
    out = ["| said | " + " | ".join(f"({s}): times, said, happened" for s in "ace") + " |\n|---|---|---|---|"]
    for lo in range(0, 100, 10):
        c = []
        for a in "ace":
            S = [r for r in R if FAM("rain")(r) and a in r["P"] and lo <= 100 * r["P"][a] < lo + 10 + (lo == 90)]
            c.append(f"{len(S)}, {100 * np.mean([r['P'][a] for r in S]):.0f}%, {100 * np.mean([r['y'] >= .01 for r in S]):.0f}%" if S else "none")
        out.append(f"| {lo} to {lo + 10}% | " + " | ".join(c) + " |")
    return "\n".join(out)


def inside(R) -> str:
    out = ["| | at or below their 10% number | in between | above their 90% number |", "|---|---|---|---|"]
    for a in ("blend", *STEPS):
        S = [(r["P"][a], r["y"]) for r in R if FAM("temps")(r) and a in r["P"]]
        if S:
            lo, hi = (100 * np.mean([f(p, y) for p, y in S]) for f in (lambda p, y: y <= p[0], lambda p, y: y > p[2]))
            out.append(f"| {a} | {lo:.0f}% | {100 - lo - hi:.0f}% | {hi:.0f}% |")
    return "\n".join(out)


def memory() -> str:
    f = DATA / "memory-score.json"
    if not f.exists():
        return "The memory check was not run."
    return "| model | asked | link between its remembered highs and the real ones, above or below normal | how often luck does as well |\n|---|---|---|---|\n" + "\n".join(f"| {m} | {v['n']} | {v['link']:+.2f} | {v['luck']:.3f} |" for m, v in read(f).items())


def used() -> str:
    C: dict = defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0])
    for f in (DATA / "answers").rglob("*.json"):
        d, c = json.loads(f.read_text(encoding="utf-8")), C[f.stem]
        t = d.get("tokens") or {}
        for i, v in enumerate((1, bool(d.get("failed")), bool(d.get("remembered")), t.get("input_tokens", 0) + t.get("cache_creation_input_tokens", 0), t.get("cache_read_input_tokens", 0), t.get("output_tokens", 0), d.get("seconds", 0))):
            c[i] += v
    out = ["| who | answers | failed | said it remembered | tokens read fresh | tokens reread from the cache | tokens written | seconds each |\n|---|---|---|---|---|---|---|---|"]
    tot = [sum(c[i] for c in C.values()) for i in range(7)]
    for n, c in [*sorted(C.items()), ("all", tot)]:
        out.append(f"| {n} | {c[0]:,} | {c[1]} | {c[2]} | {c[3]:,} | {c[4]:,} | {c[5]:,} | {c[6] / max(c[0], 1):.0f} |")
    return "\n".join(out)
