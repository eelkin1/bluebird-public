"""The bigger study (reports/bigger-study/) found that trained code beats the newest Blend at highs and lows, on past mornings. This runs
the same code (study/rival.py, unchanged) on each new morning at the study's sixty airports, saves its numbers before the weather happens,
and scores them beside the numbers Bluebird's own rules give there. Nothing here reaches the app, a briefing or a push.
Rules, written before the first morning: ops/prereg/beside.md.

    python -m bb.beside run [DAY]     this morning: pull, cut at 6:15 am ET, forecast     -> data/beside/days/<stamp>.json.xz
    python -m bb.beside settle        what happened, and the Blend's later run            -> data/beside/truth.json
    python -m bb.beside score         the table so far                                    -> reports/beside/score.md
    python -m bb.beside base TABLES   (once) the study's mornings, for the code to learn from -> data/beside/base.npz.xz
"""
import csv
import io
import json
import lzma
import math
import os
import pickle
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import numpy as np

from bb import snowstart, townlive, towntemp, usmap

ROOT = Path(__file__).resolve().parents[1]
HOME, WORK = ROOT / "data" / "beside", ROOT / "out" / "beside"
UTC, NY = UTC, ZoneInfo("America/New_York")
Z = 1.2815515655446004                                     # a bell curve's 10 and 90% points, in spreads
KINDS = ("rain", "heavy", "high", "low")
GROUPS, CODE = 5, .75                                      # the town version: groups of airports hidden in turn, and the code's share beside the Blend's


def study():
    """The study's own modules, reading and writing out/beside in place of the study's data."""
    os.environ["STUDY_DATA"] = str(WORK)
    if str(ROOT / "study") not in sys.path:
        sys.path.insert(0, str(ROOT / "study"))
    import figures
    import grade
    import lib
    import outcomes
    import places
    import pull
    import rival
    return type("Study", (), dict(figures=figures, grade=grade, lib=lib, outcomes=outcomes, places=places, pull=pull, rival=rival))


def stamp(day: date) -> str:
    """The morning's cut-off, 6:15 am in New York, as the study writes it."""
    return datetime(day.year, day.month, day.day, 6, 15, tzinfo=NY).astimezone(UTC).strftime("%Y%m%dT%H%M")


def pack(p: Path, d) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(lzma.compress(json.dumps(d, separators=(",", ":")).encode(), preset=6))


def unpack(p: Path):
    return json.loads(lzma.decompress(p.read_bytes()))


def days() -> list[dict]:
    return [unpack(f) for f in sorted((HOME / "days").glob("*.json.xz"))]


def truth() -> dict:
    f = HOME / "truth.json"
    return json.loads(f.read_text()) if f.exists() else {}


# ----- the airports' own reports ---------------------------------------------------------------------------------------------
def reports(S, a: datetime, b: datetime) -> dict[str, list[dict]]:
    """Every airport's reports between two times, asked for in one request."""
    O = S.outcomes
    q = urlencode([*[("station", p[0]) for p in S.places.PLACES], *[("data", x) for x in ("tmpf", "dwpf", "p01i", "drct", "sknt", "gust", "metar")], ("sts", f"{a:%Y-%m-%dT%H:%MZ}"), ("ets", f"{b:%Y-%m-%dT%H:%MZ}"),
                   ("tz", "Etc/UTC"), ("format", "onlycomma"), ("missing", "M"), ("trace", "T"), ("report_type", "3"), ("report_type", "4")])
    out = {p[0]: [] for p in S.places.PLACES}
    for r in csv.DictReader(io.StringIO(S.lib.get(f"{O.ASOS}?{q}").decode("utf-8", "replace"))):
        out[r["station"]].append({"t": datetime.strptime(r["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC), "f": O.num(r["tmpf"]), "td": O.num(r["dwpf"]), "p": O.num(r["p01i"]), "dir": O.num(r["drct"]), "s": O.num(r["sknt"]), "g": O.num(r["gust"]), "sky": O.sky(r["metar"]), **O.six(r["metar"])})
    return {k: sorted(v, key=lambda r: r["t"]) for k, v in out.items()}


# ----- Bluebird's own numbers today -------------------------------------------------------------------------------------------
def spread(raw, S, src: str, st: str, kind: str, d: int) -> np.ndarray:
    """Every member's high or low (K) over the hours the live curve was fitted on, as far as the study's files hold them: a low from 00Z to 12Z (18Z in the West)."""
    T, i = S.figures.tabled(raw)[src, kind], S.figures.IX[st]
    west = usmap.state(*S.places.BY[st][2:4]) in towntemp.WEST
    a, b = (24 * d + 12, 24 * d + 30) if kind == "high" else (24 * d, 24 * d + (18 if west else 12))
    H = range(a + (6 if src == "gefs" else 3), b + 1, 6 if src == "gefs" else 3)
    v = (np.max if kind == "high" else np.min)([T[h][:, i] for h in H], axis=0) if all(h in T for h in H) else np.array([])
    return v[~np.isnan(v)]


def today(raw, S, st: str, x: dict, highs: dict, ground: dict, now: datetime):
    """What Bluebird's own rules give for one question from the same files. Rain: half the Blend, half the ensembles' average (bb.snowstart).
    Highs and lows: the town curve (bb.townlive), as its 10, 50 and 90% points in F. None where a source is missing."""
    kind, d = x["kind"], x["days"]
    if kind in ("rain", "heavy"):
        k = "wet" if kind == "rain" else "quarter"
        votes = {"noaa": x.get(f"gefs_{k}"), "ecmwf": x.get(f"ec_{k}")}
        return None if None in votes.values() or x.get("blend_new") is None else round(snowstart.combine(votes, x["blend_new"])[0], 4)
    by = {n: v for n, s in (("gefs", "gefs"), ("ecmwf", "ec")) if len(v := spread(raw, S, s, st, kind, d)) >= townlive.FEW}
    q = {m: x.get(f"blend_07_{m}") for m in (10, 50, 90)}
    if len(by) < 2 or None in q.values():
        return None
    K = lambda f: (f - 32) / 1.8 + 273.15
    way, day = {"high": "max", "low": "min"}[kind], now.date() + timedelta(days=d)
    before = highs.get(d - 1) if kind == "low" else None
    t = townlive.terms(way, day, {n: dict(enumerate(v)) for n, v in by.items()}, {"pcts": {str(m): K(v) for m, v in q.items()}}, None if before is None else {"pcts": {"50": K(before)}}, ground, now.replace(hour=0, minute=0))
    X, W, _ = towntemp.design({k: np.array([v], float) for k, v in t.items()}, way)
    mu, sig = (float(v[0]) for v in towntemp.curve(np.array(townlive._fit()[way]["par"]), X, W))
    return [round((mu + s * sig - 273.15) * 1.8 + 32, 2) for s in (-Z, 0, Z)]


# ----- what the code learns from ----------------------------------------------------------------------------------------------
def used(c: str) -> bool:
    """The numbers the upgraded code may read: never the Blend's later runs, and not the groups that didn't earn a place."""
    return "blend_13" not in c and "blend_19" not in c and not c.startswith(("d_", "tr_"))


def base(folder: Path) -> None:
    """The study's own mornings and what happened on them, once."""
    S, out = study(), {}
    S.outcomes.DATA = S.rival.DATA = folder
    for kind in KINDS:
        T = S.rival.load(kind)
        cols = [c for c in T["X"] if used(c)]
        out |= {f"{kind}_X": np.array([T["X"][c] for c in cols], np.float32), f"{kind}_cols": np.array(cols), f"{kind}_y": T["y"]} | {f"{kind}_{k}": T[k] for k in ("stamp", "place", "days")}
    b = io.BytesIO()
    np.savez(b, **out)
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / "base.npz.xz").write_bytes(lzma.compress(b.getvalue(), preset=9))


def held() -> dict:
    z = np.load(io.BytesIO(lzma.decompress((HOME / "base.npz.xz").read_bytes())))
    return {k: z[k] for k in z.files}


def table(B: dict, D: list[dict], Y: dict, kind: str) -> dict:
    """The study's mornings and every one since, in the shape the study's code reads."""
    cols, rows = B[f"{kind}_cols"].tolist(), [(d["stamp"], x) for d in D for x in d["rows"] if x["kind"] == kind]
    X = np.hstack([B[f"{kind}_X"].astype(float), np.array([[np.nan if x["x"].get(c) is None else x["x"][c] for _, x in rows] for c in cols], float).reshape(len(cols), -1)])
    new = lambda k: [x[k] for _, x in rows]
    y = [Y.get(s, {}).get(f"{x['place']} {kind} {x['days']}") for s, x in rows]
    T = {"X": dict(zip(cols, X)), "stamp": np.array([*B[f"{kind}_stamp"].tolist(), *[s for s, _ in rows]]), "place": np.array([*B[f"{kind}_place"].tolist(), *new("place")]),
         "days": np.array([*B[f"{kind}_days"].tolist(), *new("days")], int), "y": np.concatenate([B[f"{kind}_y"].astype(float), np.array([np.nan if v is None else v for v in y], float)]), "line": {"rain": .01, "heavy": .25}.get(kind)}
    T["day"] = np.array([date(int(s[:4]), int(s[4:6]), int(s[6:8])).toordinal() for s in T["stamp"].tolist()])
    return T


def misses(B: dict, D: list[dict], Y: dict, now: datetime, window) -> dict:
    """{(airport, kind): how far its highs or lows fell from the Blend's middle number for tomorrow, over the 14 days before} (study/page.py's rule)."""
    out: dict = {}
    for kind in ("high", "low"):
        T = table(B, D, Y, kind)
        for s, p, d, v, m in zip(T["stamp"].tolist(), T["place"].tolist(), T["days"].tolist(), T["y"].tolist(), T["X"]["blend_07_50"].tolist()):
            t0 = datetime.strptime(s, "%Y%m%dT%H%M").replace(tzinfo=UTC)
            if d == 1 and now - timedelta(days=16) <= t0 < now and window(kind, t0.replace(hour=0, minute=0), d)[1] + timedelta(hours=1) <= now and not math.isnan(v - m):
                out.setdefault((p, kind), []).append(v - m)
    return {k: round(float(np.mean(v)), 2) for k, v in out.items() if len(v) >= 5}


def forecast(S, B: dict, D: list[dict], Y: dict, st: str) -> dict:
    """The code's numbers for one morning, learned from earlier mornings alone (rival.folds keeps out the last five days)."""
    day, out = date(int(st[:4]), int(st[4:6]), int(st[6:8])).toordinal(), {}
    for kind in KINDS:
        T = table(B, [d for d in D if d["stamp"] <= st], Y, kind)
        for (s, p, d), v in S.rival.predict(T, kind, [day], past_only=True, groups=S.rival.kept(kind)).items():
            if s == st:
                out[f"{p} {kind} {d}"] = round(float(v["code"]), 4) if kind in ("rain", "heavy") else [round(float(q), 2) for q in v["code"]]
    return out


def hidden(S) -> list[set]:
    """The airports in five fixed groups, spread over the regions: each group stands in for places the code never learned from."""
    order = sorted(S.places.PLACES, key=lambda p: (p[5], p[0]))
    return [{p[0] for p in order[i::GROUPS]} for i in range(GROUPS)]


def town(S, B: dict, D: list[dict], Y: dict, st: str) -> dict:
    """The version for a place with no airport of its own (ops/prereg/beside-places.md): it learns from the other 48 airports, reads no airport reports,
    two-week misses or allowances, and is three parts code to one part Blend."""
    day, out, R = date(int(st[:4]), int(st[4:6]), int(st[6:8])).toordinal(), {}, S.rival
    for kind in KINDS:
        T, wet = table(B, [d for d in D if d["stamp"] <= st], Y, kind), kind in ("rain", "heavy")
        C = R.columns(T, True, False, R.kept(kind))
        blend = T["X"]["blend_new"] if wet else np.column_stack([T["X"][f"blend_07_{m}"] for m in (10, 50, 90)])
        for g in hidden(S):
            mine = np.isin(T["place"], list(g))
            T1 = T | {"y": np.where(mine, np.nan, T["y"]), "place": np.full(len(mine), "any")}
            for tr, te in R.folds(T1, [day], True):
                te = te[mine[te] & (T["stamp"][te] == st)]
                if len(te):
                    line, trees = (R.rain_line, R.rain_trees) if wet else (R.temp_line, R.temp_trees)
                    v = (line(T1, C, tr, te) + trees(T1, C, tr, te)) / 2
                    v = CODE * (v if wet else np.sort(v, axis=1)) + (1 - CODE) * blend[te]
                    out |= {f"{T['place'][i]} {kind} {T['days'][i]}": round(float(q), 4) if wet else [round(float(x), 2) for x in q] for i, q in zip(te, v) if not np.isnan(q).any()}
    return out


# ----- the three jobs ---------------------------------------------------------------------------------------------------------
def rows_of(raw, S, R: dict, G: dict, now: datetime) -> list[dict]:
    out = []
    for p in S.places.PLACES:
        N = S.figures.numbers(raw, R[p[0]], p[0], now)
        highs = {d: x["blend_07_50"] for (k, d), x in N.items() if k == "high"}
        for (kind, d), x in N.items():
            out.append({"place": p[0], "kind": kind, "days": d, "today": today(raw, S, p[0], x | {"kind": kind, "days": d}, highs, G[p[0]], now), "x": {k: v for k, v in x.items() if used(k) and k != "days"}})
    return out


def run(day: date) -> str:
    S, st, made = study(), stamp(day), datetime.now(UTC)
    now, f = S.lib.when(st), HOME / "days" / f"{st}.json.xz"
    if f.exists():
        return f"{st} is already saved; a saved morning is never changed"
    if made < now:
        return f"{st}: the cut-off hasn't come yet"
    late = made > now + timedelta(hours=6)                  # filled in afterwards: it teaches the code and is never scored
    S.pull.pull({"stamp": st, "kind": "live", "places": []})
    raw = pickle.loads((WORK / "raw" / f"{st}.pkl").read_bytes())
    B, D, Y = held(), days(), truth()
    odd = [f"{k} {t}" for k, t in raw["posted"].items() if t > now] + [f"blend {k}" for k, v in (raw["blend"] | raw["blend_before"]).items() if v["posted"] > now]
    if odd:
        raise ValueError(f"later than the cut-off: {odd[:3]}")
    R = reports(S, now - timedelta(hours=14), now)
    doc = {"stamp": st, "made": f"{made:%Y-%m-%dT%H:%M:%SZ}", "scored": not late, "posted": {k: str(v) for k, v in raw["posted"].items()}, "rows": rows_of(raw, S, R, json.loads((HOME / "ground.json").read_text()), now)}
    E = misses(B, D, Y, now, S.figures.window)
    for x in doc["rows"]:
        if x["kind"] in ("high", "low"):
            x["x"]["recent_miss"] = E.get((x["place"], x["kind"]))
    C, W = forecast(S, B, [*D, doc], Y, st), town(S, B, [*D, doc], Y, st)
    for x in doc["rows"]:
        k = f"{x['place']} {x['kind']} {x['days']}"
        x["code"], x["town"] = C.get(k), W.get(k)
    doc["saved"] = f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
    pack(f, doc)
    n = sum(x["code"] is not None for x in doc["rows"])
    return f"{st}: {n} of {len(doc['rows'])} numbers saved at {doc['saved']}{' (filled in afterwards, not scored)' if late else ''}"


def settle(now: datetime | None = None) -> str:
    """Every window that closed at least three hours ago, and each morning's 13Z Blend, the rival that came out later."""
    S, Y, now = study(), truth(), now or datetime.now(UTC)
    want = [(d["stamp"], x, S.figures.window(x["kind"], S.lib.when(d["stamp"]).replace(hour=0, minute=0), x["days"])) for d in days() for x in d["rows"] if f"{x['place']} {x['kind']} {x['days']}" not in Y.get(d["stamp"], {})]
    want = [w for w in want if w[2][1] + timedelta(hours=3) <= now]
    if want:
        R = reports(S, min(w[2][0] for w in want) - timedelta(hours=2), now)
        for s, x, (a, b, _) in want:
            v = S.outcomes.happened(x["kind"], R[x["place"]], a, b)
            if v is not None or b + timedelta(days=3) < now:      # reports still missing after three days stay missing
                Y.setdefault(s, {})[f"{x['place']} {x['kind']} {x['days']}"] = v
        (HOME / "truth.json").write_text(json.dumps(Y, separators=(",", ":"), sort_keys=True) + "\n")
    later = 0
    for d in days():
        f, t0 = HOME / "later" / f"{d['stamp']}.json", S.lib.when(d["stamp"])
        if d["scored"] and not f.exists() and now > t0.replace(hour=20, minute=30):
            raw = {"blend": S.pull.blend(t0), "quarter": {k: np.array(v) for k, v in S.pull.quarter(t0)[0].items()}}
            out = {}
            for p in S.places.PLACES:
                N = S.figures.bulletins(raw, p[0])
                for kind, leads in S.lib.CFG["leads"].items():
                    for n in leads:
                        v = S.figures.window(kind, t0.replace(hour=0, minute=0), n)[2]
                        if kind == "heavy":
                            q = float(raw["quarter"][12, n][S.figures.IX[p[0]]]) / 100
                        elif kind == "rain":
                            q = next((q / 100 for s in ("nbs", "nbe") if (q := S.figures.at(N.get((s, "13"), {}), "P12", v)) is not None and 0 <= q <= 100), None)
                        else:
                            q = [S.figures.at(N.get(("nbp", "13"), {}), "TXN" + m, v) for m in ("P1", "P5", "P9")]
                            q = None if None in q else q
                        out[f"{p[0]} {kind} {n}"] = q
            f.parent.mkdir(exist_ok=True)
            f.write_text(json.dumps(out, separators=(",", ":")) + "\n")
            later += 1
    return f"{len(want)} windows settled, {later} later Blend runs saved"


def scored() -> list[dict]:
    """One line per question that has a number from both and an outcome: what each said and what happened."""
    Y, out = truth(), []
    for d in days():
        f = HOME / "later" / f"{d['stamp']}.json"
        L = json.loads(f.read_text()) if f.exists() else {}
        for x in d["rows"] if d["scored"] else ():
            k = f"{x['place']} {x['kind']} {x['days']}"
            y, t = Y.get(d["stamp"], {}).get(k), x["kind"] in ("high", "low")
            blend = [x["x"].get(f"blend_07_{m}") for m in (10, 50, 90)] if t else x["x"].get("blend_new")
            if y is not None and x["code"] is not None and x["today"] is not None:
                out.append({"stamp": d["stamp"], "place": x["place"], "kind": x["kind"], "days": x["days"], "y": y, "P": {"code": x["code"], "town": x.get("town"), "today": x["today"], "blend": blend, "later": L.get(k)}, "nws": x["x"].get("nws") if t else None})
    return out


def mornings() -> list[dict]:
    """Each saved morning: whether it counts, when it was saved, and how many of its questions haven't settled."""
    Y = truth()
    return [{"stamp": d["stamp"], "counts": d["scored"], "saved": datetime.fromisoformat(d["saved"]),
             "waiting": sum(x["days"] >= 1 and f"{x['place']} {x['kind']} {x['days']}" not in Y.get(d["stamp"], {}) for x in d["rows"])} for d in days()]


def main(argv: list[str]) -> int:
    job = argv[0] if argv else "run"
    if job == "base":
        base(Path(argv[1]))
    elif job == "run":
        print(run(date.fromisoformat(argv[1]) if len(argv) > 1 else datetime.now(NY).date()))
    elif job == "settle":
        print(settle())
    elif job == "score":
        from bb import besidescore
        print(besidescore.write(scored(), mornings(), datetime.now(NY)))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
