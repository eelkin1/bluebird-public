"""The sealed pages and their questions, and the table of numbers behind them.
    uv run --frozen python study/page.py count     then   pages     then   table
then defaults, which needs scikit-learn (uv run --frozen --with scikit-learn==1.10.0 ...).
Two versions of every page, with the trained code's own number beside each question. numbers: everything the code reads, and nothing a person wrote. text: the same, and the words of people:
the local office's discussion, the airport's own forecast, and the national centers' discussions. The questions are the same in both."""
import concurrent.futures as cf
import io
import lzma
import os
import pickle
import random
import re
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import figures
import numpy as np
from figures import IX, f, members, point_forecast, window
from lib import CFG, DATA, pages, plan, read, when, write
from outcomes import airport, happened
from pull import stamps
from places import BY, PLACES

NY = ZoneInfo("America/New_York")
KEEP = {"nbs": "UTC FHR TXN XND TMP TSD DPT SKY WDR WSP GST P06 P12 Q06 Q12 T12 PZR PSN".split(), "nbe": "UTC FHR TXN XND P12 Q12".split(),
        "nbp": "UTC FHR TXNMN TXNSD TXNP1 TXNP2 TXNP5 TXNP7 TXNP9".split()}
WIDE = {"nbs": 200, "nbe": 56, "nbp": 56}
VERSIONS = ("numbers", "text")


def clock(t, tz) -> str:
    x = t.astimezone(tz)
    return f"{x:%a} {(x.hour - 1) % 12 + 1} {'AM' if x.hour < 12 else 'PM'}"


def called(st) -> str:
    return f"{BY[st][1]} (K{st})"


# ----- the evidence ------------------------------------------------------------------------------
def ens_table(raw, st, now, tz):
    out, d0 = [], now.replace(hour=0, minute=0)
    names = (("gefs", "American 00Z"), ("gefs_prev", "American 12Z, the run before"), ("ec", "European 00Z"))
    for kind, leads in CFG["leads"].items():
        for d in leads if kind != "heavy" else []:
            a, b, _ = window(kind, d0, d)
            c = []
            for src, n in names:
                m = members(raw, src, st, kind, d)
                if len(m) >= 20:
                    c.append(f"{n} {100 * np.mean(m >= .01):.0f}% wet, {100 * np.mean(m >= .1):.0f}% with 0.1 in, {100 * np.mean(m >= .25):.0f}% with 0.25 in, middle {np.median(m):.2f}, top tenth {np.quantile(m, .9):.2f} in" if kind == "rain" else f"{n} " + "/".join(f"{np.quantile(m, q):.0f}" for q in (.1, .5, .9)))
            out.append(f"{kind}, {clock(a, tz)} to {clock(b, tz)}" + ("" if kind == "rain" else ", 10/50/90 F") + ": " + "; ".join(c))
    return "\n".join(out)


def hourly(raw, st, now, tz):
    i, c, out = IX[st], now.replace(hour=6, minute=0), []
    lab = lambda t: f"{t.astimezone(tz):%a%H}"  # noqa: E731
    H, G = raw["hrrr"], raw["gfs"]
    row = []
    for h in range(3, 49, 3):
        k = h - 1
        ws = (H[st, "u"][k] ** 2 + H[st, "v"][k] ** 2) ** .5 * 2.237
        row.append(f"{lab(c + timedelta(hours=h))}:{f(H[st, 't'][k]):.0f}F,{ws:.0f}g{max(H[st, 'g'][k - 2:k + 1]) * 2.237:.0f},{sum(H[st, 'p'][k - 2:k + 1]) / 25.4:.2f}in" + (f",cape{H[st, 'c'][k]:.0f}" if H[st, "c"][k] >= 250 else ""))
    out.append("HRRR 06Z, every 3 h, local time (temperature, wind g gust mph, rain in the 3 h before): " + " ".join(row))
    row = [f"{lab(c + timedelta(hours=h))}:{f(G['t', h][i]):.0f}F,{(G['u', h][i] ** 2 + G['v', h][i] ** 2) ** .5 * 2.237:.0f}mph,{G['p', h][i] / 25.4:.2f}in" for h in range(6, 67, 6) if ("t", h) in G and ("p", h) in G]
    out.append("GFS 06Z, every 6 h: " + " ".join(row))
    return "\n".join(out)


def trend(N, now, tz) -> str:
    """How each source's number for each question has moved over its last three runs, oldest first: the same moves the trained code reads."""
    out, d0 = [], now.replace(hour=0, minute=0)
    runs = {"blend": "Blend 19Z, 01Z, newest", "gfs": "GFS 18Z, 00Z, 06Z", "hrrr": "HRRR 18Z, 00Z, 06Z"}
    for (kind, d), x in N.items():
        if kind == "heavy":
            continue
        c = []
        for src, name in runs.items():
            v, a, b = x.get({"blend": "blend_new" if kind == "rain" else "blend_07_50"}.get(src, src)), x.get(f"tr_{src}1"), x.get(f"tr_{src}2")
            if v is None or a is None:
                continue
            old = [v - a] if b is None else [v - a - b, v - a]
            say = (lambda q: f"{100 * q:.0f}%") if kind == "rain" and src == "blend" else (lambda q: f"{abs(q):.2f} in") if kind == "rain" else (lambda q: f"{q:.0f}")
            c.append(f"{name if b is not None else name.split(', ', 1)[0].split()[0] + ' ' + name.split(', ', 1)[1]}: " + ", ".join(say(q) for q in (*old, v)))
        if kind == "rain" and x.get("aifs") is not None:
            c.append(f"European AI model 00Z: {x['aifs']:.2f} in")
        elif x.get("aifs") is not None:
            c.append(f"European AI model 00Z: {x['aifs']:.0f}")
        a, b, _ = window(kind, d0, d)
        out.append(f"{kind}, {clock(a, tz)} to {clock(b, tz)}: " + "; ".join(c))
    return "\n".join(out)


def words(t, most) -> str:
    """A bulletin's own words, without its headings' blank lines and its closing links."""
    t = re.split(r"\n(?:Graphics available|WPC discussions|\$\$|&&)", t)[0]
    return re.sub(r"\n\s*\n+", "\n", t).strip()[:most]


def national(raw) -> str:
    """The national centers' discussions, each day of the rainfall outlook cut to its opening."""
    T, out = {k: v[1] for k, v in raw["national"].items()}, []
    for k, name, most in (("PMDSPD", "Weather Prediction Center, the next two days", 3200), ("QPFERD", "Weather Prediction Center, where rain may cause flooding", 0), ("QPFHSD", "Weather Prediction Center, heavy snow and ice", 2200),
                          ("SWODY1", "Storm Prediction Center, today", 1900), ("SWODY2", "Storm Prediction Center, tomorrow", 1500), ("SWODY3", "Storm Prediction Center, the day after", 1200)):
        if k in T:
            out.append(f"### {name}\n" + (words(T[k], most) if most else "\n".join(words(p, 1700) for p in re.split(r"\n(?=Day [123]\s*\n)", T[k])[1:4])))
    return "\n".join(out) or "not available"


def taf(raw, st) -> str:
    t = raw["taf"].get(f"TAF{st}")
    return "\n".join(x.rstrip() for x in t[1].strip().splitlines()[3:] if x.strip()) if t else "not available"


def reports(st, now, tz):
    K = figures.known(airport(st), now)
    K = K[::3] + ([K[-1]] if K and (len(K) - 1) % 3 else [])
    n = lambda v: 0 if v is None else v  # noqa: E731
    return " ".join(f"{r['t'].astimezone(tz):%H%M} {r['f']:.0f}/{r['td']:.0f}F {n(r['dir']):.0f}@{n(r['s']) * 1.15078:.0f}{('g%.0f' % (r['g'] * 1.15078)) if r['g'] else ''}{'' if r['sky'] is None else f" sky {100 * r['sky']:.0f}%"}{' rain' if n(r['p']) > 0 else ''};" for r in K) or "none"


def recent(stamp) -> dict:
    """{(airport, kind): (mean miss, mornings)}: how far the airport's own number fell from the Blend's middle number for tomorrow, over the 14 days before; only windows that had closed by the cut-off."""
    now, out = when(stamp), {}
    for m in plan()["mornings"]:
        t0, f_ = when(m["stamp"]), DATA / "rows" / f"{m['stamp']}.pkl"
        if not now - timedelta(days=16) <= t0 < now or not f_.exists():
            continue
        for _, st, kind, d, x in pickle.loads(f_.read_bytes()):
            if kind in figures.WATER or d != 1 or x["blend_07_50"] is None:
                continue
            a, b, _ = window(kind, t0.replace(hour=0, minute=0), d)
            if b + timedelta(hours=1) <= now and (v := happened(kind, airport(st), a, b)) is not None:
                out.setdefault((st, kind), []).append(v - x["blend_07_50"])
    return {k: (float(np.mean(v)), len(v)) for k, v in out.items() if len(v) >= 5}


def lately(E, st) -> str:
    c = [f"{kind}s came in {abs(E[st, kind][0]):.1f} F {'above' if E[st, kind][0] >= 0 else 'below'} it on average ({E[st, kind][1]} days)" for kind in ("high", "low") if (st, kind) in E]
    return "The Blend's middle number for tomorrow, over the last two weeks here: " + ("; ".join(c) or "too few days to say") + "."


def discussion(t, limit=6500):
    t = re.split(r"\n\.(?:AVIATION|MARINE|TIDES|CLIMATE|HYDROLOGY|FIRE|BEACHES|EQUIPMENT)", t)[0]
    return re.sub(r"\n\s*\n+", "\n", t)[:limit] or "not available"


def bulletin(prod, b):
    """The useful rows of the Blend's text."""
    return "\n".join(x[:WIDE[prod]].rstrip() for k, x in enumerate(b.rstrip().splitlines()) if k < 2 or x.split()[:1] and x.split()[0] in KEEP[prod])


# ----- the questions ------------------------------------------------------------------------------
def questions(N, st, now, rng):
    """The same for every airport: rain, highs and lows at each lead, and one yes-or-no question on tomorrow's high. No line on the page comes from a person's forecast."""
    d0, Q = now.replace(hour=0, minute=0), []
    for kind, leads in CFG["leads"].items():
        for d in leads:
            a, b, _ = window(kind, d0, d)
            Q.append({"place": st, "kind": kind, "days": d, "form": "points" if kind in ("high", "low") else "chance", "line": {"rain": .01, "heavy": .25}.get(kind), "a": a.isoformat(), "b": b.isoformat()})
    mid, off = N["high", 1]["blend_07_50"], rng.choice(CFG["high_line_offsets"])
    if mid is not None:
        a, b, _ = window("high", d0, 1)
        Q.append({"place": st, "kind": "high", "days": 1, "form": "line", "line": round(mid) + off, "a": a.isoformat(), "b": b.isoformat()})
    return Q


def point_table(part) -> str:
    """The Weather Service's point forecast: when it was issued and its table. The page already names the airport."""
    if not part:
        return "not available"
    t = re.sub(r"(?m)^[A-Z]{3}\d{3}-\d{6}-\s*\n(?:.*\n){1,3}?.*\d+\.\d+N\s+\d+\.\d+W.*\n", "", part)
    return "\n".join(x.rstrip() for x in t.strip().splitlines() if x.strip() and not re.match(r"(RH|Obvis|Wind chill|Min chill|Heat|Max heat|Min hum)", x))


NOTE = ("Times are local to each place. Rain is rain or melted snow at the airport's gauge. Highs and lows are the airport's extremes over the hours given, in whole degrees F. "
        "In the Blend's tables TXN is the high (listed at 00 UTC) or low (at 12 UTC), XND its standard deviation, TXNP1, P2, P5, P7 and P9 the 10, 25, 50, 75 and 90% points, P12 the chance of 0.01 in in the 12 hours before, Q12 the water in hundredths of an inch, winds in knots.")


CODED = "Beside each question stands the number the trained code gives: ordinary code that has read every number on this page and learned from earlier weather at sixty airports how far to trust each.\n"


def render(raw, P, qs, N, now, version, E) -> str:
    """One version of a page. `qs` are the page's questions, already numbered, and `N` the numbers of its airports."""
    body, ask, last = [f"\n## What the national centers wrote\n{national(raw)}"] if version == "text" else [], [], None
    for st in P:
        tz = ZoneInfo(BY[st][6])
        part = point_forecast(raw, st, now)[1]
        parts = [f"\n## {called(st)}",
                 "### Weather Service point forecast\n" + point_table(part),
                 "### National Blend, its newest run; its percentiles come from its 07Z run\n" + "\n".join(bulletin(p, raw["blend"][p, r]["text"][st]) for p, r in (("nbs", "new"), ("nbe", "new"), ("nbp", "07")) if raw["blend"].get((p, r), {"text": {}})["text"].get(st)),
                 "The Blend's chance of 0.25 in or more, from its 00Z grids: " + "; ".join(f"{clock(a, tz)} to {clock(b, tz)} {raw['quarter'][0, d][IX[st]]:.0f}%" for d in CFG["leads"]["heavy"] for a, b, _ in [window("heavy", now.replace(hour=0, minute=0), d)]),
                 f"### Ensemble members\n{ens_table(raw, st, now, tz)}\n### Other models\n{hourly(raw, st, now, tz)}",
                 f"### How each source has moved, run to run, oldest first\n{trend(N[st], now, tz)}",
                 f"### Airport reports, last 12 hours, local time (temperature/dew point, wind from @ mph, part of the sky covered)\n{reports(st, now, tz)}\n{lately(E, st)}"]
        if version == "text":
            parts.append(f"### The airport's own forecast (TAF, times in UTC)\n{taf(raw, st)}\n### Forecast discussion, {BY[st][4]}\n{discussion(raw['afd'].get(BY[st][4]) or '')}")
        body.append("\n".join(parts))
    for q in qs:
        tz = ZoneInfo(BY[q["place"]][6])
        if q["place"] != last:
            last = q["place"]
            ask.append(f"\n{called(last)}:")
        when_ = " to ".join(clock(datetime.fromisoformat(q[x]), tz) for x in "ab")
        ask.append(f"- {q['id']}: " + {"chance": f"chance of {q['line']} in or more of rain, {when_}", "points": f"{q['kind']}, {when_}: 10%, 50% and 90% points", "line": f"chance of a high of {q.get('line')} F or more, {when_}"}[q["form"]])
    return f"# The evidence as it stood at {now.astimezone(NY):%a %d %b %Y}, 6:15 AM ET\n\n{NOTE}\n\n## The questions\n{CODED}" + "\n".join(ask) + "\n" + "\n".join(body) + "\n"


# ----- the checks: nothing later than the cut-off, and no person's words where they don't belong -----------------------------
def leaks(raw, now) -> list[str]:
    bad = [f"{k} posted {t}" for k, t in raw["posted"].items() if t > now]
    B = {k: v for k, v in raw["blend"].items() if k[1] in ("07", "new")} | raw["blend_before"]
    bad += [f"blend {k} posted {v['posted']}" for k, v in B.items() if v["posted"] > now]
    for k in ("afd", "pfm"):
        bad += [f"{k} {w} stamped {max(s)}" for w, t in raw.get(k, {}).items() if (s := stamps(t, now)) and max(s) > now]
    for k in ("national", "taf"):
        bad += [f"{w} stamped {max(s)}" for w, (_, t) in raw[k].items() if not (s := stamps(t, now)) or max(s) > now - timedelta(minutes=CFG["text_lag_min"])]
    return bad


PROSE = ("Forecast discussion", "National centers", "national centers", "Prediction Center", "(TAF", ".SHORT TERM", ".LONG TERM", "SYNOPSIS", "Convective Outlook")


def count(m) -> str:
    """First pass: every airport's numbers for one morning."""
    raw, now = pickle.loads((DATA / "raw" / f"{m['stamp']}.pkl").read_bytes()), when(m["stamp"])
    if b := leaks(raw, now):
        raise ValueError(f"later than the cut-off: {b[:3]}")
    rows = [(m["stamp"], p[0], kind, d, x) for p in PLACES for (kind, d), x in figures.numbers(raw, airport(p[0]), p[0], now).items()]
    (DATA / "rows").mkdir(exist_ok=True)
    (DATA / "rows" / f"{m['stamp']}.pkl").write_bytes(pickle.dumps(rows))
    return f"{len(rows)} rows"


def build(m) -> str:
    """Second pass, once every morning is counted: the pages, and the recent misses beside the numbers."""
    raw, now, out, E = pickle.loads((DATA / "raw" / f"{m['stamp']}.pkl").read_bytes()), when(m["stamp"]), [], recent(m["stamp"])
    N: dict = {}
    for _, st, kind, d, x in pickle.loads((DATA / "rows" / f"{m['stamp']}.pkl").read_bytes()):
        N.setdefault(st, {})[kind, d] = x
    for page in [p for p in pages() if p["stamp"] == m["stamp"]]:
        P, qs = m["places"][5 * page["half"]:5 * page["half"] + 5], []
        rng = random.Random(m["seed"] + 1 + page["half"])
        for st in P:
            qs += [q | {"region": BY[st][5]} for q in questions(N[st], st, now, rng)]
        for n, q in enumerate(qs, 1):
            q["id"] = f"K{n}"
        for v in VERSIONS:
            text = render(raw, P, qs, N, now, v, E)
            if v == "numbers" and (b := [w for w in PROSE if w in text]):
                raise ValueError(f"{page['id']}-{v} holds a person's words: {b}")
            write(DATA / "pages" / f"{page['id']}-{v}.md", text)
        write(DATA / "keys" / f"{page['id']}.json", {"id": page["id"], "stamp": m["stamp"], "places": P, "questions": qs, "posted": {k: str(v) for k, v in raw["posted"].items()} | {f"blend {k[0]} {k[1]}": f"run of {v['cycle']:%HZ}, posted {v['posted']}" for k, v in (raw["blend"] | raw["blend_before"]).items()} | {k: f"stamped {v[0]}" for k, v in raw["national"].items()}})
        out.append(f"{page['id']}:{len(qs)}")
    write(DATA / "misses" / f"{m['stamp']}.json", {f"{s} {k}": [round(v, 2), n] for (s, k), (v, n) in E.items()})          # last: this file is what says the morning is built
    return " ".join(out)


def table():
    """Every number of every airport and morning in one file: what the trained code learns from and is tested on. It holds no outcomes."""
    rows = []
    for m in plan()["mornings"]:
        if (p := DATA / "rows" / f"{m['stamp']}.pkl").exists():
            f_ = DATA / "misses" / f"{m['stamp']}.json"
            E = read(f_) if f_.exists() else {}
            rows += [(s, st, k, d, x | {"recent_miss": E.get(f"{st} {k}", [None])[0]} if k in ("high", "low") else x) for s, st, k, d, x in pickle.loads(p.read_bytes())]
    (DATA / "table").mkdir(exist_ok=True)
    for kind in CFG["leads"]:
        S = [r for r in rows if r[2] == kind]
        cols = sorted({k for r in S for k in r[4]})
        X = np.array([[np.nan if r[4].get(c) is None else r[4][c] for c in cols] for r in S], dtype=np.float32)
        b = io.BytesIO()
        np.savez(b, X=X.T, cols=np.array(cols), stamp=np.array([r[0] for r in S]), place=np.array([r[1] for r in S]), days=np.array([r[3] for r in S], dtype=np.int8))
        (DATA / "table" / f"{kind}.npz.xz").write_bytes(lzma.compress(b.getvalue(), preset=6))
        print(kind, X.shape, round((DATA / "table" / f"{kind}.npz.xz").stat().st_size / 1e6, 1), "MB")


def numbers(job):
    """The trained code's own numbers for one kind of question: the upgraded code's, or the first one's."""
    import rival
    kind, new, days = job
    return kind, new, {k: v["code"] for k, v in rival.predict(rival.load(kind), kind, days, past_only=True, groups=rival.kept(kind) if new else ()).items()}


def defaults():
    """The trained code's number beside each question, from code trained only on mornings whose outcomes were already in, as it would have been live.
    And, sealed in every page's key before any forecast: which of its questions are hard, by the evidence alone."""
    import rival
    from grade import above, hard, table_rows
    P, G, taught = [p for p in pages() if (DATA / "keys" / f"{p['id']}.json").exists()], {}, {}
    days = sorted({when(p["stamp"]).date().toordinal() for p in P})
    for kind in CFG["leads"]:
        T = rival.load(kind)
        for tr, te in rival.folds(T, days, True):
            taught |= dict.fromkeys(T["stamp"][te].tolist(), len(set(T["day"][tr].tolist())))

    os.environ["OMP_NUM_THREADS"] = "1"
    with cf.ProcessPoolExecutor(int(os.environ.get("JOBS", "3"))) as ex:
        for kind, new, D in ex.map(numbers, [(kind, new, days) for kind in CFG["leads"] for new in (True, False)]):
            G |= {(new, kind, *k): v for k, v in D.items()}
            print(kind, "upgraded" if new else "first", len(D), flush=True)

    def answer(new, stamp, q):
        v = G.get((new, q["kind"], stamp, q["place"], q["days"]))
        if v is None or not np.all(np.isfinite(v)):
            return None
        return round(float(v), 2) if q["form"] == "chance" else [int(round(x)) for x in v] if q["form"] == "points" else round(float(above({10: v[0], 50: v[1], 90: v[2]}, q["line"] - .5)), 2)
    marks, none = hard(table_rows(), P), 0
    for p in P:
        f_ = DATA / "keys" / f"{p['id']}.json"
        K = read(f_)
        D, old = ({q["id"]: answer(new, p["stamp"], q) for q in K["questions"]} for new in (True, False))
        if None in [*D.values(), *old.values()]:
            D, old = {}, {}
        write(f_, K | {"default": D, "old": old, "learned_from": taught.get(p["stamp"], 0)} | marks[p["id"]])
        none += not D                                          # too early for the code to have learned anything: nobody is asked about this page
        for ver in VERSIONS if D else ():
            g = DATA / "pages" / f"{p['id']}-{ver}.md"
            t = re.sub(r" \[the code: [^\n]*\]$", "", g.read_text(encoding="utf-8"), flags=re.M)
            for k, v in D.items():
                t, n = re.subn(rf"^(- {k}: .*)$", lambda m, v=v: f"{m[1]} [the code: {v}]", t, count=1, flags=re.M)
                if n != 1:
                    raise ValueError(f"{p['id']} {k} is not on its page")
            write(g, t)
    print(len(P) - none, "pages with the code's numbers;", none, "too early for it")


def tried(job):
    fn, m = job
    try:
        return m["stamp"], fn(m), True
    except Exception as e:  # noqa: BLE001 - reported and left out; the page never exists, so nobody is asked
        return m["stamp"], f"NOT BUILT {type(e).__name__} {str(e)[:200]}", False


def main(args):
    """count | pages | table | defaults, in that order; `count` may run while mornings are still being pulled."""
    if args[:1] == ["table"]:
        return table()
    if args[:1] == ["defaults"]:
        return defaults()
    fn, folder = {"count": (count, "rows"), "pages": (build, "misses")}[args[0]]
    ext = {"rows": "pkl", "misses": "json"}[folder]
    M = [m for m in plan()["mornings"] if (m["stamp"] in args[1:] if args[1:] else not (DATA / folder / f"{m['stamp']}.{ext}").exists()) and (DATA / "raw" / f"{m['stamp']}.ok").exists()]
    bad = 0
    with cf.ProcessPoolExecutor(int(os.environ.get("JOBS", "3"))) as ex:
        for stamp, what, ok in ex.map(tried, [(fn, m) for m in M]):
            bad += not ok
            print(stamp, what, flush=True)
    return bad


if __name__ == "__main__":
    sys.exit(1 if main(sys.argv[1:]) else 0)
