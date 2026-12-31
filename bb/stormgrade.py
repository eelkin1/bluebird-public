"""Each storm's grades for the models, as storms pass, and for the forecasters' calls about them (rules: ops/prereg/storm-models.md and
ops/prereg/storm-model-calls.md).

    python -m bb.stormgrade [--now T]      grades every storm that is over and prints what the Scorecard says

- `step` runs in the hourly run after bb.stormtrend: it reads the new analyses, grades each finished storm's tracks into
  `ledger/stormmodels/<first time>-<where>.json`, then one storm's snow while time lasts.
- `payload` is the Scorecard's `storms.models`: past storms (data/stormmodels/grades.json.gz) and live ones in one count.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from bb import cards, config, net, stormbt, stormmodelbt as B, stormmodels as M, stormtrack, stormtrend

UTC = timezone.utc
OUT = Path("ledger/stormmodels")
CENTRES = stormtrend.MAIN / "centres.json"
PAST = Path("data/stormmodels/grades.json.gz")
KM_MI = 1.609344


def cfg() -> dict:
    return M.cfg()["grade"]


def _t(s: str) -> datetime:
    return cards.parse_utc(s, "time")


# ----- where the storms really were --------------------------------------------------------------------------------------
def centres(now: datetime, root: Path, get=None, reader=None) -> dict:
    """{model: {time: centres}} of the last days' analyses, reading only the times not kept yet."""
    try:
        have = json.loads((root / CENTRES).read_text())
    except (OSError, ValueError):
        have = {m: {} for m in B.MODELS}
    last = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=float(cfg()["after_h"]))
    last -= timedelta(hours=last.hour % 6)
    first = max(_t(cfg()["from"]), last - timedelta(hours=float(cfg()["back_h"])))
    want = [first + timedelta(hours=6 * k) for k in range(max(0, int((last - first).total_seconds() // 21600) + 1))]
    out: dict = {}
    for m in B.MODELS:
        out[m] = {}
        for t in want:
            k = cards.utc_text(t)
            got = have.get(m, {}).get(k)
            if got is None:
                got = (reader or M._centres)(m, t, 0, B.area(), get or stormtrend_get(), None)
            if got is not None:
                out[m][k] = [[round(x, 2) for x in q] for q in got]
    if out != have:
        (root / CENTRES).parent.mkdir(parents=True, exist_ok=True)
        (root / CENTRES).write_text(json.dumps(out, separators=(",", ":")) + "\n")
    return out


def stormtrend_get():
    from bb import natens
    return natens._fetch


def real(kept: dict) -> tuple[datetime, list[list[tuple]]] | None:
    """(clock start, the real storms) in the kept analyses."""
    times = sorted(set(kept["gfs"]) & set(kept["ecmwf"]))
    if len(times) < 3:
        return None
    t0, tr = _t(times[0]), []
    for m in B.MODELS:
        by = {(_t(k) - t0).total_seconds() / 3600: [tuple(q) for q in v] for k, v in kept[m].items()}
        tr.append(stormtrack.link({h: v for h, v in by.items() if h >= 0}, stormtrack.cfg()["track"], 6))
    return t0, M.truth(*tr)


def name(t0: datetime, k: list) -> str:
    return f"{t0 + timedelta(hours=k[0][0]):%Y%m%dT%H}-{round(k[0][1])}N{round(-k[0][2])}W"


# ----- one storm's grades ----------------------------------------------------------------------------------------------------
def grade_tracks(i: int, storms: list, t0: datetime, root: Path) -> list[dict]:
    """[{run, f, <model>: {km, right, ahead, pa} or None}] for each time each 00Z run of every model could have it."""
    out, reach = [], M.cfg()["past"]["reach_h"]
    k = storms[i]
    a, b = t0 + timedelta(hours=k[0][0] - reach), t0 + timedelta(hours=k[-1][0])
    t = a.replace(hour=0, minute=0) + timedelta(days=1)
    while t < b:
        h0 = (t - t0).total_seconds() / 3600
        on = [(j, [(q[0] - h0, *q[1:]) for q in s if 0 <= q[0] - h0 <= reach]) for j, s in enumerate(storms)]
        on = [(j, s) for j, s in on if len(s) >= 2]
        mine = next((s for j, s in on if j == i), None)
        made = {m: stormtrend.load(root, t, m) for m in stormtrend.MODELS}
        if mine and any(made.values()):
            err = {}
            for m, d in made.items():
                if d:
                    got = M.match([s for _, s in on], d["tracks"])
                    n = next((got[x] for x in got if on[x][0] == i), None)
                    err[m] = {} if n is None else {e["h"]: e for e in M.errors(mine, d["tracks"][n])}
            for h, la, lo, _ in mine:
                if h > 12 and M.inside(la, lo):
                    out.append({"run": f"{t:%Y%m%d}", "f": h} | {m: None if h not in e else {x: None if e[h][x] is None else round(e[h][x], 1) for x in ("km", "right", "ahead", "pa")}
                                                                for m, e in err.items()})
        t += timedelta(days=1)
    return out


def days(rows: list[dict]) -> dict:
    """{day N: {model: {km, right, ahead, both (with the European and American both there)}}}: one number a storm, a mean over its runs and times."""
    out = {}
    for n in M.cfg()["past"]["days"]:
        day = [r for r in rows if B.day_of(r["f"]) == n and r.get("gfs") and r.get("ecmwf")]
        if not day:
            continue
        mean = lambda m, x, rs: (lambda v: round(float(np.mean(v)), 1) if v else None)([r[m][x] for r in rs if r[m][x] is not None])      # noqa: E731
        out[str(n)] = {m: {x: mean(m, x, day) for x in ("km", "right", "ahead")} for m in B.MODELS}
        three = [r for r in day if r.get("geps")]
        if three:
            out[str(n)]["geps"] = {x: mean("geps", x, three) for x in ("km", "right", "ahead")} | {"beside": {m: mean(m, "km", three) for m in B.MODELS}}
    return out


def grade_snow(k: list, storms: list, t0: datetime, root: Path, get=None) -> dict | None:
    """{"rows": [...]} of one storm's snow behind and ahead of the centre, made and measured; {"none": True} when it brought too little; None: not all in yet."""
    grid, seen = B.Around(), {}
    obs = B.snowy(k, t0, seen, grid)
    if any(v is None for v in seen.values()):
        return None
    if not obs:
        return {"none": True}
    rows, last = [], 24 * max(M.cfg()["snow"]["days"]) + 12
    for h, v in obs.items():
        t = t0 + timedelta(hours=h)
        for d in range(1, last // 24 + 2):
            run = (t - timedelta(days=d)).replace(hour=0) + (timedelta(days=1) if t.hour else timedelta())
            f = (t - run).total_seconds() / 3600
            if not 12 < f <= last:
                continue
            h0 = (run - t0).total_seconds() / 3600
            reach = M.cfg()["past"]["reach_h"]
            on = [[(q[0] - h0, *q[1:]) for q in s if 0 <= q[0] - h0 <= reach] for s in storms]
            mine = [(q[0] - h0, *q[1:]) for q in k if 0 <= q[0] - h0 <= reach]
            on = [s for s in on if len(s) >= 2]
            for m in B.MODELS:
                doc = stormtrend.load(root, run, m)
                if doc is None or mine not in on:
                    continue
                j = M.match(on, doc["tracks"]).get(on.index(mine))
                q = None if j is None else B._mid([tuple(x) for x in doc["tracks"][j]], f)
                if not q:
                    continue
                try:
                    made = B.at(B.snow_field(m, run, int(f), get), *grid.spots(*q))
                except (OSError, StopIteration, ValueError, net.Throttled):
                    continue
                ok = np.isfinite(made) & np.isfinite(v) & np.isfinite(B.at(seen[t], *grid.spots(*q)))
                tot = lambda x, w: round(float(x[ok & w].sum()), 4)                                                    # noqa: B023, E731
                rows.append({"m": m, "run": f"{run:%Y%m%d}", "f": f, "back": [tot(made, grid.back), tot(v, grid.back)], "front": [tot(made, ~grid.back), tot(v, ~grid.back)]})
    return {"rows": rows}


def graded(root: Path) -> list[dict]:
    return [json.loads(f.read_text()) | {"file": f.name} for f in sorted((root / OUT).glob("*.json"))]


def step(now: datetime, root: Path, get=None, reader=None, snow=None) -> list[Path]:
    """Grades the storms that are over; the paths written."""
    began, out = time.monotonic(), []
    got = real(centres(now, root, get, reader))
    if got is None:
        return out
    t0, storms = got
    done = {d["id"]: d for d in graded(root)}
    todo = []
    for i, k in enumerate(storms):
        here = [q[0] for q in k if M.inside(q[1], q[2])]        # one that has gone out to sea is over for us, however long it lives there
        if k[0][0] <= 0 or len(here) < 2 or now < t0 + timedelta(hours=here[-1] + cfg()["over_h"]):
            continue                        # already under way when the record starts, still going, or not over this half of the country
        key = name(t0, k)
        if key not in done:
            rows = grade_tracks(i, storms, t0, root)
            f = root / OUT / f"{key}.json"
            f.parent.mkdir(parents=True, exist_ok=True)
            done[key] = {"id": key, "start_utc": cards.utc_text(t0 + timedelta(hours=k[0][0])), "end_utc": cards.utc_text(t0 + timedelta(hours=k[-1][0])),
                         "real": [[cards.utc_text(t0 + timedelta(hours=q[0])), round(q[1], 2), round(q[2], 2), round(q[3])] for q in k],
                         "days": days(rows), "rows": rows, "snow": None}
            f.write_text(json.dumps(done[key], separators=(",", ":")) + "\n")
            out.append(f)
        todo.append((key, k))
    for key, k in todo:
        if done[key].get("snow") is not None or time.monotonic() - began > cfg()["seconds"]:
            continue
        s = (snow or grade_snow)(k, storms, t0, root)
        if s is None and now > t0 + timedelta(hours=k[-1][0] + cfg()["give_up_h"]):
            s = {"unmeasured": True}
        if s is not None:
            f = root / OUT / f"{key}.json"
            f.write_text(json.dumps({q: v for q, v in done[key].items() if q != "file"} | {"snow": s}, separators=(",", ":")) + "\n")
            out.append(f)
    return list(dict.fromkeys(out))


# ----- the forecasters' calls ---------------------------------------------------------------------------------------------------
def his(d: dict, p: dict, pass_utc: str) -> dict | None:
    """"""
    from bb import stormcamps
    c, t0 = stormtrack.cfg()["camps"], _t(d["start_utc"])
    tr = [((_t(q[0]) - t0).total_seconds() / 3600, q[1], q[2], q[3]) for q in d["real"]]
    x = stormcamps.passing(tr, p["lat"], p["lon"]) if len(tr) > 1 else None
    if not x or x["km"] > c["reach_km"] or abs((t0 + timedelta(hours=x["h"]) - _t(pass_utc)).total_seconds()) / 3600 > c["window_h"]:
        return None
    return x


def _inhand(root: Path, at: datetime, m: str) -> dict | None:
    """The newest kept run of a model that was out at a time."""
    for t in stormtrend.cycles(at):
        if (at - t).total_seconds() / 3600 >= float(M.cfg()["models"][m]["after_h"]) and (d := stormtrend.load(root, t, m)):
            return d
    return None


def closest(d: dict, runs: dict[str, dict]) -> dict[str, float]:
    """{model: mean distance from the real track, km}, over the times every one of them has it."""
    got = {}
    for m, r in runs.items():
        t = _t(r["run_utc"])
        real_ = [((_t(q[0]) - t).total_seconds() / 3600, q[1], q[2], q[3]) for q in d["real"]]
        real_ = [q for q in real_ if q[0] >= 0]
        j = M.match([real_], r["tracks"]).get(0) if len(real_) > 1 else None
        if j is not None:
            got[m] = {cards.utc_text(t + timedelta(hours=e["h"])): e["km"] for e in M.errors(real_, r["tracks"][j])}
    both = set.intersection(*(set(v) for v in got.values())) if len(got) > 1 else set()
    return {m: round(float(np.mean([v[k] for k in both]))) for m, v in got.items()} if both else {}


def shift(root: Path, at: datetime, p: dict, storm: dict) -> str | None:
    """"""
    c, was = M.cfg()["calls"], []
    for m in stormtrend.MODELS:
        a = _inhand(root, at, m)
        b = a and stormtrend.load(root, _t(a["run_utc"]) + timedelta(hours=c["shift_h"]), m)
        if a and b:
            x, y = stormtrend.passes(a, p, storm), stormtrend.passes(b, p, storm)
            if not x.get("none") and not y.get("none"):
                was.append(y["km"] - x["km"])
    if not was:
        return None
    d, still = float(np.mean(was)), M.cfg()["trend"]["still_km"]
    return "closer" if d < -still else "farther" if d > still else "same"


def back_snow(d: dict) -> str | None:
    """Was the American model's snow behind the centre too much, right or too little? From its runs about two days ahead."""
    c, rows = M.cfg()["calls"], [r for r in ((d.get("snow") or {}).get("rows") or []) if r["m"] == "gfs"]
    for n in (c["snow_day"], 1, 3):
        v = [r["back"] for r in rows if B.day_of(r["f"]) == n]
        if v:
            made, real_ = (sum(x[i] for x in v) for i in (0, 1))
            if made + real_ < c["spots_m"]:
                return None
            r = made / real_ if real_ else math.inf
            return "too much" if r > c["much"] else "too little" if r < c["little"] else "about right"
    return None


STANDING = {"closest": "ecmwf", "shift": "same", "back_snow": "too much"}
BLIND = {"closest": 1 / 3, "shift": 1 / 3, "back_snow": 1 / 3}


def calls(root: Path, now: datetime) -> list[dict]:
    """[{seat, name, kind, said, right, happened, code (was the standing call right), pass_utc, place}] of every call that can be scored, one a storm, seat and kind."""
    from bb import stormteam
    c, done, chosen = M.cfg()["calls"], graded(root), {}
    for t in stormteam.takes(root):
        at = _t(t["at_utc"])
        for s in t["storms"]:
            p = s.get("spot")
            for k in s["takes"]:
                if not p or not k.get("models"):
                    continue
                ahead = (_t(s["pass_utc"]) - at).total_seconds() / 3600
                if ahead < c["least_h"]:
                    continue
                key = next((q for q in chosen if q[0] == k["seat"] and q[1] == s["place"] and stormteam.apart(q[2], s["pass_utc"]) <= stormtrack.cfg()["score"]["chain_h"]), (k["seat"], s["place"], s["pass_utc"]))
                old = chosen.get(key)
                if old and ahead < c["lead_h"] <= old["ahead"]:
                    continue
                chosen[key] = {"ahead": ahead, "at": at, "p": p, "s": s, "k": k}
    out = []
    for (seat, place, _), q in chosen.items():
        s, said = q["s"], q["k"]["models"]
        if now < _t(s["pass_utc"]) + timedelta(hours=cfg()["over_h"]):
            continue
        d = min((x for x in done if his(x, q["p"], s["pass_utc"])), key=lambda x: his(x, q["p"], s["pass_utc"])["km"], default=None)
        row = {"seat": seat, "name": q["k"]["name"], "place": place, "pass_utc": s["pass_utc"]}
        if said.get("closest") and d:
            km = closest(d, {m: r for m in stormtrend.MODELS if (r := _inhand(root, q["at"], m))})
            if km and said["closest"] in km:
                near = [m for m, v in km.items() if v <= min(km.values()) + c["same_km"]]
                out.append(row | {"kind": "closest", "said": said["closest"], "right": said["closest"] in near, "happened": min(km, key=km.get), "code": STANDING["closest"] in near, "km": km})
        if said.get("shift") and (h := shift(root, q["at"], q["p"], {"pass_utc": s["pass_utc"], "side_km": s.get("side_km")})):
            out.append(row | {"kind": "shift", "said": said["shift"], "right": said["shift"] == h, "happened": h, "code": h == STANDING["shift"]})
        if said.get("back_snow") and d and (h := back_snow(d)):
            out.append(row | {"kind": "back_snow", "said": said["back_snow"], "right": said["back_snow"] == h, "happened": h, "code": h == STANDING["back_snow"]})
    return out


# ----- what the Scorecard says ----------------------------------------------------------------------------------------------------
def past(root: Path) -> dict:
    return stormbt.read(root / PAST)


def _tracks(rows: list[dict]) -> dict:
    """`rows`: [{day: {model: {km}}}], one a storm -> {day: {storms, km {model}, diff, range, closer}}."""
    out = {}
    for n in map(str, M.cfg()["past"]["days"]):
        got = [r[n] for r in rows if n in r]
        if not got:
            continue
        d = np.array([g["gfs"]["km"] - g["ecmwf"]["km"] for g in got])
        rg = B.spread(d) if len(d) > 1 else [-math.inf, math.inf]
        out[n] = {"storms": len(got), "km": {m: round(float(np.mean([g[m]["km"] for g in got]))) for m in B.MODELS}, "won": round(float(np.mean(d > 0)) * 100),
                  "closer": None if len(d) < M.cfg()["past"]["storms_min"] or rg[0] * rg[1] <= 0 else "ecmwf" if rg[0] > 0 else "gfs"}
    return out


def _snow(rows: list) -> dict | None:
    """`rows`: one a storm, [American back made, measured, front made, measured, then the European's]."""
    if not rows:
        return None
    s = np.sum(rows, axis=0)
    pct = lambda i: None if not s[i + 1] else round((s[i] / s[i + 1] - 1) * 100)                 # noqa: E731
    return {"storms": len(rows), "gfs": {"back": pct(0), "front": pct(2)}, "ecmwf": {"back": pct(4), "front": pct(6)}}


def snow_row(d: dict) -> list | None:
    """One live storm as the past test keeps it: means over the runs both models have, days 1 to 3."""
    by: dict = {}
    for r in ((d.get("snow") or {}).get("rows") or []):
        by.setdefault((r["run"], r["f"]), {})[r["m"]] = r
    v = [[*x["gfs"]["back"], *x["gfs"]["front"], *x["ecmwf"]["back"], *x["ecmwf"]["front"]] for x in by.values() if len(x) == 2]
    return [round(float(x), 4) for x in np.mean(v, axis=0)] if v else None


def short(root: Path) -> dict:
    """One line for the storm page: {day, storms, models [{model, label, km}]} at the day that is judged."""
    n = str(M.cfg()["past"]["judge_day"])
    t = _tracks([r["days"] for r in past(root)["storms"]] + [d["days"] for d in graded(root)])[n]
    return {"day": int(n), "storms": t["storms"], "closer": t["closer"], "models": [{"model": m, "label": stormtrend.label(m), "km": t["km"][m]} for m in ("ecmwf", "gfs")]}


def tally(rows: list[dict]) -> dict:
    """{n, right, code, blind, verdict} for one kind of call; the bar is storm-score.md's: two standard deviations of the storms where exactly one was right."""
    n, r, k = len(rows), sum(x["right"] for x in rows), sum(x["code"] for x in rows)
    split = sum(x["right"] != x["code"] for x in rows)
    said = None if n < M.cfg()["calls"]["judge_min"] else "better" if r - k > 2 * math.sqrt(split) else "worse" if k - r > 2 * math.sqrt(split) else "no better"
    return {"of": n, "right": r, "code": k, "blind": round(n / 3, 1), "verdict": said}


SAY = {"ecmwf": "European", "gfs": "American", "geps": "Canadian", "closer": "Closer", "farther": "Farther away", "same": "About the same",
       "too much": "Too much", "about right": "About right", "too little": "Too little"}
KINDS = {"closest": "Which model comes closest", "shift": "Which way the forecast moves next", "back_snow": "American snow behind the storm"}


def payload(root: Path, now: datetime) -> dict:
    from bb import stormtable
    old, live = past(root), graded(root)
    rows, new = [r["days"] for r in old["storms"]], [d["days"] for d in live if d["days"]]
    hold = [r["snow"] for r in old["storms"] if r.get("snow")]
    fresh = [s for d in live if (s := snow_row(d))]
    ca = [d["days"][n]["geps"] for n in [str(M.cfg()["past"]["judge_day"])] for d in live if "geps" in d["days"].get(n, {})]
    said = calls(root, now)
    seats = {}
    for x in said:
        seats.setdefault((x["seat"], x["name"]), []).append(x)
    return {
        "tracks": _tracks(rows + new), "judge_day": M.cfg()["past"]["judge_day"], "canadian": {"storms": len(ca), "needs": M.cfg()["past"]["storms_min"], "km": round(float(np.mean([c["km"] for c in ca]))) if ca else None},
        "live": {"storms": len(new), "tracks": _tracks(new), "snow": _snow(fresh)}, "snow": _snow(hold + fresh), "habits": old["habits"], "claim": old["claim"],
        "calls": [{"seat": s, "name": n, "kinds": [{"kind": k, "label": KINDS[k], **tally(v)} for k in KINDS if (v := [x for x in xs if x["kind"] == k])]} for (s, n), xs in seats.items()],
        "said": [{"day": stormtable.on(_t(x["pass_utc"]), "America/New_York"), "place": x["place"], "name": x["name"], "label": KINDS[x["kind"]], "said": SAY[x["said"]], "happened": SAY[x["happened"]], "right": x["right"]}
                 for x in sorted(said, key=lambda x: x["pass_utc"], reverse=True)[:12]]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stormgrade")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = _t(a.now) if a.now else datetime.now(UTC)
    print([str(p) for p in step(now, config.ROOT)], file=sys.stderr)
    print(json.dumps(payload(config.ROOT, now), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
