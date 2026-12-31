"""Storms on the Scorecard: which way each one went, and who called it (rules written first: ops/prereg/storm-score.md).

    python -m bb.stormscore [--now T]      scores every storm that is over and prints what the Scorecard says"""

from __future__ import annotations

import argparse
import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bb import cards, config, stormcamps, stormrun, stormtable, stormteam, stormtrack

UTC = timezone.utc
OUT = Path("ledger/storms")


def settings() -> dict:
    return stormtrack.cfg()["score"]


def _t(s: str) -> datetime:
    return cards.parse_utc(s, "time")


# ----- the storms the page listed --------------------------------------------------------------------------------------
def listed(recs: list[dict]) -> list[list[dict]]:
    """Every storm, as the tables that showed it, oldest first: [{at_utc, run, place, table}]."""
    chains: list[list[dict]] = []
    for r in recs:
        if r.get("cut_off"):
            continue                    # its tables are the last run's
        free = [c for c in chains if _t(r["at_utc"]) - _t(c[-1]["at_utc"]) < timedelta(days=3)]
        for t in stormrun.tables(r):
            mine = {"at_utc": r["at_utc"], "run": r["run"], "key": r["key"], "place": stormrun.place_of(t, r), "table": t}
            near = min(free, key=lambda c: stormteam.apart(c[-1]["table"]["storm"]["pass_utc"], t["storm"]["pass_utc"]), default=None)
            if near and stormteam.apart(near[-1]["table"]["storm"]["pass_utc"], t["storm"]["pass_utc"]) <= settings()["chain_h"]:
                near.append(mine)
                free.remove(near)
            else:
                chains.append([mine])
    return chains


def recent(root: Path, now: datetime) -> list[dict]:
    """The records a storm still to be scored can be in; the older ones are only history."""
    first = f"w{now - timedelta(days=16):%Y%m%dT%H%M%SZ}"
    return stormrun.records(root, first)


def lead(q: dict) -> float:
    return (_t(q["table"]["storm"]["pass_utc"]) - _t(q["at_utc"])).total_seconds() / 3600


def counted(chain: list[dict]) -> dict | None:
    """The forecast that counts: the newest with odds at least `lead_h` ahead, or else at least `least_h`."""
    got = [q for q in chain if not q["table"].get("early")]
    for h in (settings()["lead_h"], settings()["least_h"]):
        if ok := [q for q in got if lead(q) >= h]:
            return ok[-1]
    return None


def over(chain: list[dict]) -> datetime:
    return max(_t(q["table"]["window_utc"][1]) for q in (chain[-1], counted(chain) or chain[-1]))


# ----- what happened ----------------------------------------------------------------------------------------------------
def analysed(p: dict, a: datetime, b: datetime, get=None) -> list[list[tuple]]:
    """The storm tracks around a place in NOAA's analyses between two times, hours counted from `a`. Raises when one can't be read: asked again tomorrow."""
    from bb import grib, natens, stormbt
    get, c = get or natens._fetch, stormtrack.cfg()
    hours = list(range(0, int((b - a).total_seconds() // 3600) + 1, 6))

    def one(h):
        u = stormbt.ANL.format(t=a + timedelta(hours=h))
        e = next(x for x in grib.parse_idx(get(u + ".idx").decode()) if x.var == "PRMSL")
        la, lo, v = stormtrack.decode(grib.fetch_one((u, e), get), stormtrack.box(p["lat"], p["lon"], c), 2)
        return h, stormtrack.centres(v, la, lo, c["track"])
    with ThreadPoolExecutor(6) as pool:
        return stormtrack.link(dict(pool.map(one, hours)), c["track"], 6)


def way_of(q: dict, tracks: list, t0: datetime) -> tuple[int | None, dict | None]:
    """"""
    from bb import stormbt
    c, t, p = stormtrack.cfg()["camps"], q["table"], q["place"]
    hour = lambda s: (_t(s) - t0).total_seconds() / 3600             # noqa: E731
    centres = iter(t["groups"])
    ways = [{"away": True} if w.get("away") else {"centre": (lambda g: (g[0] / c["side_scale_km"], hour(g[1]) / c["hour_scale"]))(next(centres))} for w in t["ways"]]
    side = t["storm"].get("side_km")
    if side is None:
        near = [(g[0], w["pct"] or 1) for g, w in zip(t["groups"], [w for w in t["ways"] if not w.get("away")])]
        side = sum(a * b for a, b in near) / sum(b for _, b in near)
    seen = [x for x in (stormcamps.passing(k, p["lat"], p["lon"]) for k in tracks) if x and x["km"] <= c["reach_km"]]
    return stormbt.happened({"hour": hour(t["storm"]["pass_utc"]), "side_km": side}, ways, seen)


def measured(q: dict, now: datetime, get=None) -> dict:
    """Rain and top gust at the nearest airport over the storm's window: {rain: m, gust: m/s, station}; None where nothing usable came."""
    from bb import events, grib, outcomes, tripreceipt
    p, w = q["place"], q["table"]["window_utc"]
    out: dict = {}
    for key, group in (("rain", "rain"), ("gust", "wind")):
        ev = tripreceipt._event({"place": p, "tz": p["tz"]}, group, _t(w[0]), _t(w[1]))
        got = outcomes.decide(ev, events.classify(ev), now, get or grib.http_get)
        out[key] = None if got is None or got["value"] is None else got["value"]
        out["waiting"] = out.get("waiting", False) or got is None
        if got and got.get("source"):
            out["station"] = got["source"]
    return out


def inside(v: float | None, r: dict | None, slack: float) -> bool | None:
    return None if v is None or not r else r["p10"] - slack <= v <= r["p90"] + slack


# ----- one storm ----------------------------------------------------------------------------------------------------------
def picks(q: dict, chain: list[dict], said: list[dict], tracks: list, t0: datetime) -> list[dict]:
    """Each forecaster's newest take that stood with the forecast, against the ways of the table they read."""
    out = []
    by_run = {x["run"]: x for x in chain}
    for seat in stormteam.JOB:
        for d in reversed(said):
            x = by_run.get(d["table_run"])
            if x is None or x["at_utc"] > q["at_utc"]:
                continue
            s = min(d["storms"], key=lambda s: stormteam.apart(s["pass_utc"], x["table"]["storm"]["pass_utc"]), default=None)
            take = next((k for k in (s or {}).get("takes", []) if k["seat"] == seat), None)
            if s is None or stormteam.apart(s["pass_utc"], x["table"]["storm"]["pass_utc"]) > 1 or take is None or take["pick"] is None:
                continue
            way, _ = way_of(x, tracks, t0)
            out.append({"seat": seat, "name": stormteam.name(seat), "pick": s["ways"][take["pick"]]["name"], "sure": take["sure"], "take": take["take"],
                        "at_utc": d["at_utc"], "ways": len(s["ways"]), "right": way == take["pick"]})
            break
    return out


def favourite(ways: list[dict]) -> int | None:
    top = max(w["pct"] for w in ways)
    return None if sum(w["pct"] == top for w in ways) > 1 else next(i for i, w in enumerate(ways) if w["pct"] == top)


def score(chain: list[dict], said: list[dict], now: datetime, get=None, tracks=None) -> dict | None:
    """The storm's line for the ledger, or None while a report may still come."""
    from bb import stormbt
    q = counted(chain)
    last = chain[-1]["table"]["storm"]["pass_utc"]
    if q is None:
        return {"v": 1, "id": last[:13], "pass_utc": last, "place": chain[-1]["place"], "scored_utc": cards.utc_text(now), "counted": False, "why": "It was found less than a day ahead, or only as an early look."}
    t, late = q["table"], now >= over(chain) + timedelta(hours=settings()["give_up_h"])
    a, b = _t(t["window_utc"][0]) - timedelta(hours=24), _t(t["window_utc"][1]) + timedelta(hours=24)
    a = a.replace(hour=a.hour // 6 * 6, minute=0, second=0)
    b = min(b, now - timedelta(hours=8))
    tracks = tracks if tracks is not None else analysed(q["place"], a, b, get)
    way, at = way_of(q, tracks, a)
    wx = measured(q, now, get)
    if wx["waiting"] and not late:
        return None
    ways = [{k: w.get(k) for k in ("name", "pct", "away", "means")} | {"rain": (w.get("here") or {}).get("rain"), "gust": (w.get("here") or {}).get("gust")} for w in t["ways"]]
    fav, shares = favourite(t["ways"]), [w["pct"] / 100 for w in t["ways"]]
    went = ways[way] if way is not None else {}
    return {"v": 1, "id": last[:13], "pass_utc": last, "place": q["place"], "scored_utc": cards.utc_text(now), "counted": len(ways) > 1,
            "why": None if len(ways) > 1 else "The page gave only one way it could go.",
            "forecast": {"run": q["run"], "at_utc": q["at_utc"], "lead_h": round(lead(q)), "ways": ways, "far": t.get("far")},
            "went": {"way": way, "name": went.get("name"), "km": at and round(at["km"]), "toward": at and stormtable.toward(at["x"], at["y"]), "at_utc": at and cards.utc_text(a + timedelta(hours=at["h"]))},
            "code": {"pick": fav, "right": None if fav is None else fav == way, "brier": round(stormbt.brier(shares, way), 4), "equal": round(stormbt.brier([1 / len(shares)] * len(shares), way), 4)},
            "team": picks(q, chain, said, tracks, a),
            "measured": {k: wx.get(k) for k in ("rain", "gust", "station")} | {"rain_in": inside(wx["rain"], went.get("rain"), 0.00127), "gust_in": inside(wx["gust"], went.get("gust"), 0.5)}}


def update(root: Path, now: datetime, get=None, tracks=None) -> list[Path]:
    """Scores each storm that is over and not yet scored."""
    recs, said, out = recent(root, now), stormteam.takes(root), []
    done = scored(root)
    for chain in listed(recs):
        last = chain[-1]["table"]["storm"]["pass_utc"]
        if now < over(chain) + timedelta(hours=settings()["settle_h"]) or any(d["id"] == last[:13] for d in done):
            continue
        s = score(chain, said, now, get, tracks)
        if s:
            f = root / OUT / f"{last[:13].replace('-', '')}.json"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(s, indent=1, ensure_ascii=False) + "\n")
            out.append(f)
    return out


def scored(root: Path) -> list[dict]:
    return [json.loads(f.read_text()) for f in sorted((root / OUT).glob("*.json"))]


# ----- what the Scorecard says -----------------------------------------------------------------------------------------------
def tally(rows: list[tuple[bool, int]]) -> dict:
    """[(right, how many ways)] as {right, of, blind: what a blind pick would get, luck: one standard deviation of that}."""
    return {"right": sum(r for r, _ in rows), "of": len(rows), "blind": round(sum(1 / n for _, n in rows), 1),
            "luck": round(math.sqrt(sum((1 / n) * (1 - 1 / n) for _, n in rows)), 2)}


def verdict(t: dict) -> tuple[str, str]:
    """(words, tone) for the model runs' count beside a blind pick's, by the rule written before the first storm was scored."""
    if t["of"] < settings()["judge_min"]:
        return f"Right on {t['right']} of {t['of']} so far", "none"
    return _beside(t["right"] - t["blind"], t["luck"], "a blind pick")


def _beside(d: float, sd: float, what: str) -> tuple[str, str]:
    far = settings()["judge_sd"] * sd
    return (f"Better than {what}", "green") if d > far else (f"Worse than {what}", "red") if d < -far else (f"No better than {what}", "amber")


def against(rows: list[tuple[bool, bool]]) -> dict:
    """A forecaster beside the model runs' favorite, on the storms both called: [(forecaster right, favorite right)]. Only storms where
    one was right and the other wrong tell them apart; were they equally good, each of those would be a coin toss."""
    split = sum(a != b for a, b in rows)
    out = {"of": len(rows), "right": sum(a for a, _ in rows), "favorite": sum(b for _, b in rows), "luck": round(math.sqrt(split), 2)}
    out["verdict"], out["tone"] = (None, "none") if len(rows) < settings()["judge_min"] else _beside(out["right"] - out["favorite"], out["luck"], "the models' favorite")
    return out


def _day(utc: str, tz: str) -> str:
    return stormtable.on(_t(utc), tz)


def _row(d: dict) -> dict:
    tz, f, w = d["place"]["tz"], d.get("forecast"), d.get("went") or {}
    out = {"day": _day(w.get("at_utc") or d["pass_utc"], tz), "place": d["place"]["name"], "counted": d["counted"], "why": d.get("why")}
    if not f:
        return out
    went = w["name"] or "None of the ways on the page"
    if w.get("km") is not None:
        went += f" ({round(w['km'] / 1.609344 / 5) * 5} miles to the {w['toward']})" if w["km"] >= 20 else " (over you)"
    fav, m = d["code"]["pick"], d["measured"]
    wx = [x for x in (None if m["rain"] is None else f"{m['rain'] / 0.0254:.1f} in of rain", None if m["gust"] is None else f"a top gust of {round(m['gust'] * 2.23694)} mph") if x]
    fell = [x for x in (m.get("rain_in"), m.get("gust_in")) if x is not None]
    return out | {
        "went": went, "ahead": "a day ahead" if f["lead_h"] < 36 else f"{round(f['lead_h'] / 24)} days ahead", "measured": " and ".join(wx) + " measured nearby" if wx else "Rain and wind weren't measured nearby",
        "inside": None if not fell else "inside the range given" if all(fell) else "outside the range given" if not any(fell) else "one of the two inside the range given",
        "calls": [{"who": "Model runs", "seat": None, "said": "No favorite" if fav is None else f"{f['ways'][fav]['name']}, {f['ways'][fav]['pct']}%", "right": d["code"]["right"]}]
        + [{"who": t["name"], "seat": t["seat"], "said": f"{t['pick']}, {t['sure']}", "right": t["right"]} for t in d["team"]]}


def payload(root: Path, now: datetime) -> dict:
    """The Scorecard's storms. Nothing scored yet still says what is waiting."""
    done = scored(root)
    got = [d for d in done if d["counted"]]
    code = tally([(d["code"]["right"], len(d["forecast"]["ways"])) for d in got if d["code"]["right"] is not None])
    team = [{"seat": s, "name": stormteam.name(s), **tally([(t["right"], t["ways"]) for d in got for t in d["team"] if t["seat"] == s]),
             "beside": against([(t["right"], d["code"]["right"]) for d in got for t in d["team"] if t["seat"] == s and d["code"]["right"] is not None])} for s in stormteam.JOB]
    chains, said = listed(recent(root, now)), stormteam.takes(root)
    ids, wait = {d["id"] for d in done}, []
    for c in chains:
        last = c[-1]
        if last["table"]["storm"]["pass_utc"][:13] in ids or now - _t(last["at_utc"]) > timedelta(days=9):
            continue                    # scored, or long gone
        w = last["table"]["ways"]
        fav = None if last["table"].get("early") else favourite(w)
        s = next((s for d in reversed(said) for s in d["storms"] if stormteam.apart(s["pass_utc"], last["table"]["storm"]["pass_utc"]) <= stormtrack.cfg()["camps"]["same_h"] and s["takes"]), None)
        wait.append({"day": _day(last["table"]["storm"]["pass_utc"], last["place"]["tz"]), "place": last["place"]["name"], "early": bool(last["table"].get("early")), "over": over(c) <= now,
                     "calls": [] if last["table"].get("early") else [{"who": "Model runs", "seat": None, "said": "No favorite" if fav is None else f"{w[fav]['name']}, {w[fav]['pct']}%"}]
                     + [{"who": t["name"], "seat": t["seat"], "said": f"{s['ways'][t['pick']]['name']}, {t['sure']}"} for t in (s or {}).get("takes", []) if t["pick"] is not None]})
    rain = [x for d in got for x in (d["measured"].get("rain_in"), d["measured"].get("gust_in")) if x is not None]
    expected = round(sum(max(w["pct"] for w in d["forecast"]["ways"]) / 100 for d in got if d["code"]["right"] is not None), 1)
    try:                                # each model's grades (bb.stormgrade), past storms and live: a fault there costs only its part
        from bb import stormgrade
        models = stormgrade.payload(root, now)
    except Exception:  # noqa: BLE001
        models = None
    return {"models": models, "code": code | {"expected": expected}, "team": team, "inside": {"in": sum(rain), "of": len(rain)}, "rows": [_row(d) for d in reversed(done)], "waiting": wait,
            "how": f"Each storm counts once, on the forecast that stood {settings()['lead_h'] // 24} days before it passed. Where it really went comes from NOAA's own analysis of the weather, every six hours. "
                   f"There is no verdict before {settings()['judge_min']} storms. Each forecaster is compared with the model runs' favorite, on the storms where both made a call."}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bb.stormscore")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = _t(a.now) if a.now else datetime.now(UTC)
    print([str(p) for p in update(config.ROOT, now)], file=sys.stderr)
    print(json.dumps(payload(config.ROOT, now), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
